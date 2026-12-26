from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction
from django.utils import timezone

from inventory.models import InventoryBatch, PharmacyInventoryItem
from inventory.services import PharmacyGTINResolutionError, resolve_pharmacy_gtin
from pharmacy.models import PharmacyBrand, PharmacyMembership
from sales.models import StockMovement

from .models import Purchase, PurchaseItem, PurchaseReceipt, Supplier


WRITE_ROLES = {'PHARMACY_OWNER', 'PHARMACY_MANAGER'}
PLATFORM_ROLES = {'SUPER_ADMIN', 'PLATFORM_ADMIN'}


def user_pharmacy_ids(user):
    if user.role in PLATFORM_ROLES:
        return None
    if user.role == 'PHARMACY_OWNER':
        return [user.owned_pharmacy_brand.id] if hasattr(user, 'owned_pharmacy_brand') else []
    return list(PharmacyMembership.objects.filter(user=user, status='APPROVED').values_list('pharmacy_id', flat=True))


def resolve_pharmacy(user, pharmacy_id=None):
    if user.role in PLATFORM_ROLES:
        if not pharmacy_id:
            raise ValueError('pharmacy_id is required for platform administration')
        return PharmacyBrand.objects.get(pk=pharmacy_id)
    ids = user_pharmacy_ids(user)
    if not ids:
        raise PermissionError('You do not have an approved pharmacy membership')
    if pharmacy_id and str(pharmacy_id) not in {str(value) for value in ids}:
        raise PermissionError('You are not authorized for this pharmacy')
    return PharmacyBrand.objects.get(pk=ids[0])


def scoped_supplier_queryset(user):
    ids = user_pharmacy_ids(user)
    queryset = Supplier.objects.select_related('pharmacy')
    return queryset if ids is None else queryset.filter(pharmacy_id__in=ids)


def scoped_purchase_queryset(user):
    ids = user_pharmacy_ids(user)
    queryset = Purchase.objects.select_related('pharmacy', 'supplier', 'created_by').prefetch_related('items__medicine', 'items__receipts')
    return queryset if ids is None else queryset.filter(pharmacy_id__in=ids)


class PurchaseService:
    @staticmethod
    def _internal_unit_cost(*, external_cost, unit_role, sub_units_per_base):
        """Convert supplier packaging cost to internal stock-unit cost."""
        try:
            supplier_cost = Decimal(str(external_cost))
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ValueError('Purchase cost must be a valid decimal amount.') from error

        if not supplier_cost.is_finite() or supplier_cost < Decimal('0.00'):
            raise ValueError('Purchase cost must be a finite, non-negative amount.')
        try:
            two_decimal_cost = supplier_cost.quantize(Decimal('0.01'))
        except InvalidOperation as error:
            raise ValueError('Purchase cost exceeds the supported precision.') from error
        if supplier_cost != two_decimal_cost:
            raise ValueError('Purchase cost must be representable to two decimal places.')
        if supplier_cost > Decimal('9999999999.99'):
            raise ValueError('Purchase cost exceeds the receipt cost limit.')

        units_per_external_unit = 1
        if unit_role == 'BASE' and sub_units_per_base:
            units_per_external_unit = sub_units_per_base

        try:
            internal_cost = (
                supplier_cost / Decimal(units_per_external_unit)
            ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except (InvalidOperation, TypeError, ValueError, ZeroDivisionError) as error:
            raise ValueError('Purchase cost cannot be converted to an internal unit cost.') from error

        if internal_cost * units_per_external_unit != supplier_cost:
            raise ValueError(
                'Purchase cost cannot be represented exactly as a two-decimal '
                'internal unit cost for this packaging conversion.'
            )
        if internal_cost > Decimal('99999999.99'):
            raise ValueError('Internal unit cost exceeds the inventory batch cost limit.')
        return internal_cost

    @staticmethod
    @transaction.atomic
    def create_purchase(*, user, pharmacy, supplier, items, notes=''):
        if pharmacy.verification_status != 'VERIFIED':
            raise ValueError('Purchases require a VERIFIED pharmacy')
        if supplier.pharmacy_id != pharmacy.id or supplier.status != 'ACTIVE':
            raise ValueError('Supplier is not available for this pharmacy')
        purchase = Purchase.objects.create(
            pharmacy=pharmacy, supplier=supplier, notes=notes, created_by=user,
        )
        for item in items:
            medicine = item['medicine']
            inventory_item = PharmacyInventoryItem.objects.filter(
                pharmacy=pharmacy, medicine=medicine,
            ).first()
            if not inventory_item:
                raise ValueError('Each medicine must already have a pharmacy inventory item')
            PurchaseItem.objects.create(
                purchase=purchase,
                medicine=medicine,
                inventory_item=inventory_item,
                quantity_ordered=item['quantity_ordered'],
                unit_cost=item['unit_cost'],
            )
        PurchaseService.recalculate(purchase)
        return purchase

    @staticmethod
    def recalculate(purchase):
        subtotal = sum((item.subtotal for item in purchase.items.all()), Decimal('0.00'))
        purchase.subtotal = subtotal
        purchase.total = subtotal
        purchase.save(update_fields=('subtotal', 'total', 'updated_at'))

    @staticmethod
    @transaction.atomic
    def submit(purchase, user):
        purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
        if purchase.status != 'DRAFT':
            raise ValueError('Only draft purchases can be submitted')
        if not purchase.items.exists():
            raise ValueError('A purchase must contain at least one item')
        purchase.status = 'SUBMITTED'
        purchase.submitted_at = timezone.now()
        purchase.save(update_fields=('status', 'submitted_at', 'updated_at'))
        return purchase

    @staticmethod
    @transaction.atomic
    def receive(*, purchase, purchase_item, user, quantity, batch_number, expiry_date, cost_per_unit, notes='', gtin=None):
        purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
        item = PurchaseItem.objects.select_for_update().get(pk=purchase_item.pk)
        if item.purchase_id != purchase.id:
            raise ValueError('Purchase item does not belong to this purchase')
        if purchase.status not in ('SUBMITTED', 'PARTIALLY_RECEIVED'):
            raise ValueError('Purchase is not open for receiving')
        if quantity <= 0:
            raise ValueError('Receive quantity must be greater than zero')
        if quantity > item.remaining_quantity:
            raise ValueError(f'Receive quantity exceeds remaining quantity ({item.remaining_quantity})')
        if expiry_date <= timezone.now().date():
            raise ValueError('Expiry date must be in the future')

        inventory_item = PharmacyInventoryItem.objects.select_for_update().get(pk=item.inventory_item_id)

        external_quantity = quantity
        internal_quantity = quantity
        internal_unit_cost = cost_per_unit
        external_unit_role = ''
        resolved_gtin = ''

        if gtin:
            try:
                resolved = resolve_pharmacy_gtin(purchase.pharmacy, gtin)
            except PharmacyGTINResolutionError as error:
                raise ValueError(str(error))

            if resolved['medicine'].pk != item.medicine_id:
                raise ValueError('The GTIN is associated with a different medicine.')
            if inventory_item.medicine_id != resolved['medicine'].pk:
                raise ValueError('The GTIN does not belong to this purchase inventory item.')

            configuration = resolved['configuration']
            if configuration is None:
                if resolved['unit_role'] == 'SUB_UNIT':
                    raise ValueError('This inventory item does not have a configured sub-unit.')
                unit_role = 'BASE'
                sub_units_per_base = None
            else:
                unit_role = resolved['unit_role']
                sub_units_per_base = configuration.sub_units_per_base

            if unit_role == 'SUB_UNIT':
                if not configuration or not configuration.sub_unit_name:
                    raise ValueError('This inventory item does not have a configured sub-unit.')
                internal_quantity = external_quantity
            elif unit_role == 'BASE':
                if configuration and configuration.sub_unit_name:
                    internal_quantity = external_quantity * configuration.sub_units_per_base
                else:
                    internal_quantity = external_quantity
            else:
                raise ValueError('The resolved GTIN has an invalid unit role.')

            if internal_quantity > 2147483647:
                raise ValueError('The converted internal receiving quantity is too large.')

            internal_unit_cost = PurchaseService._internal_unit_cost(
                external_cost=cost_per_unit,
                unit_role=unit_role,
                sub_units_per_base=sub_units_per_base,
            )
            external_unit_role = unit_role
            resolved_gtin = resolved['gtin']

        batch = InventoryBatch.objects.select_for_update(of=('self',)).filter(
            inventory_item_id=item.inventory_item_id, batch_number=batch_number,
        ).first()
        if batch:
            if batch.expiry_date != expiry_date or batch.cost_per_unit != internal_unit_cost:
                raise ValueError('Existing batch expiry date and cost cannot change')
            batch.quantity += internal_quantity
            batch.save(update_fields=('quantity', 'updated_at'))
        else:
            batch = InventoryBatch.objects.create(
                inventory_item=inventory_item,
                batch_number=batch_number,
                quantity=internal_quantity,
                expiry_date=expiry_date,
                cost_per_unit=internal_unit_cost,
            )

        item.received_quantity += external_quantity
        item.received_internal_quantity += internal_quantity
        item.save(update_fields=('received_quantity', 'received_internal_quantity'))
        receipt = PurchaseReceipt.objects.create(
            purchase_item=item,
            batch=batch,
            quantity=external_quantity,
            internal_quantity=internal_quantity,
            external_unit_role=external_unit_role,
            gtin=resolved_gtin,
            batch_number=batch_number,
            expiry_date=expiry_date,
            cost_per_unit=cost_per_unit,
            received_by=user,
            notes=notes,
        )
        StockMovement.objects.create(
            movement_type='RECEIVE',
            pharmacy=purchase.pharmacy,
            inventory_item=inventory_item,
            batch=batch,
            quantity_change=internal_quantity,
            reference_type='PURCHASE',
            reference_id=purchase.id,
            performed_by=user,
            notes=f'Purchase {purchase.id}: receipt {receipt.id}' + (f' - {notes}' if notes else ''),
        )
        if all(received == ordered for received, ordered in purchase.items.values_list('received_quantity', 'quantity_ordered')):
            purchase.status = 'RECEIVED'
        else:
            purchase.status = 'PARTIALLY_RECEIVED'
        purchase.save(update_fields=('status', 'updated_at'))
        return receipt
