from datetime import date, timedelta
from decimal import Decimal

from django.contrib.gis.geos import Point
from django.test import TestCase
from django.utils import timezone

from inventory.models import (
    InventoryBatch,
    PharmacyInventoryItem,
    PharmacyInventoryUnitConfiguration,
    PharmacyPackagingGTINMapping,
)
from medicine.models import (
    Medicine,
    MedicinePackaging,
    MedicinePackagingGTINSubmission,
)
from pharmacy.models import PharmacyBrand, PharmacyMembership
from sales.models import StockMovement

from .models import Purchase, PurchaseReceipt, Supplier
from .permissions import CanManageProcurement
from .services import PurchaseService, scoped_purchase_queryset, scoped_supplier_queryset


class ProcurementServiceTests(TestCase):
    @staticmethod
    def make_gtin(body):
        weighted_sum = sum(
            int(digit) * (3 if index % 2 == 0 else 1)
            for index, digit in enumerate(reversed(body))
        )
        return f'{body}{(10 - weighted_sum % 10) % 10}'

    @classmethod
    def setUpTestData(cls):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        cls.owner = User.objects.create_user(email='procurement-owner@example.com', password='pass', role='PHARMACY_OWNER')
        cls.other_owner = User.objects.create_user(email='other-owner@example.com', password='pass', role='PHARMACY_OWNER')
        cls.staff = User.objects.create_user(email='procurement-staff@example.com', password='pass', role='PHARMACY_STAFF')
        cls.pharmacy = PharmacyBrand.objects.create(
            owner=cls.owner, legal_name='A Pharmacy Ltd', brand_name='A Pharmacy',
            verification_status='VERIFIED', location=Point(3, 6),
        )
        cls.other_pharmacy = PharmacyBrand.objects.create(
            owner=cls.other_owner, legal_name='B Pharmacy Ltd', brand_name='B Pharmacy',
            verification_status='VERIFIED', location=Point(4, 7),
        )
        cls.medicine = Medicine.objects.create(
            created_by_pharmacy=cls.pharmacy, source='PHARMACY',
            generic_name='Paracetamol', brand_name='Test', strength='500mg',
            dosage_form='TABLET', route='ORAL', created_by=cls.owner,
        )
        cls.inventory_item = PharmacyInventoryItem.objects.create(
            pharmacy=cls.pharmacy, medicine=cls.medicine, selling_price=Decimal('100.00'), created_by=cls.owner,
        )
        cls.supplier = Supplier.objects.create(pharmacy=cls.pharmacy, name='Reliable Pharma', created_by=cls.owner)
        cls.other_supplier = Supplier.objects.create(pharmacy=cls.other_pharmacy, name='Other Pharma', created_by=cls.other_owner)

    def create_purchase(self, quantity_ordered=10):
        return PurchaseService.create_purchase(
            user=self.owner,
            pharmacy=self.pharmacy,
            supplier=self.supplier,
            items=[{'medicine': self.medicine, 'quantity_ordered': quantity_ordered, 'unit_cost': Decimal('25.50')}],
        )

    def configure_units_and_gtins(self, sub_unit='Strip', conversion=10):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_item,
            base_unit_name='Pack',
            sub_unit_name=sub_unit,
            sub_units_per_base=conversion,
        )
        pack_gtin = self.make_gtin('0601234567890')
        strip_gtin = self.make_gtin('0601234567891')
        pack = MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=pack_gtin,
            packaging_level='PACK',
            conversion_factor=999,
        )
        strip = MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=strip_gtin,
            packaging_level='STRIP',
            conversion_factor=1,
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=pack,
            unit_role='BASE',
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=strip,
            unit_role='SUB_UNIT',
        )
        return configuration, pack, strip

    def test_supplier_and_purchase_isolation(self):
        self.assertEqual(list(scoped_supplier_queryset(self.owner)), [self.supplier])
        self.assertEqual(list(scoped_supplier_queryset(self.other_owner)), [self.other_supplier])
        purchase = self.create_purchase()
        self.assertEqual(list(scoped_purchase_queryset(self.owner)), [purchase])
        self.assertFalse(scoped_purchase_queryset(self.other_owner).filter(pk=purchase.pk).exists())

    def test_purchase_totals_and_partial_then_full_receiving(self):
        purchase = self.create_purchase()
        self.assertEqual(purchase.subtotal, Decimal('255.00'))
        PurchaseService.submit(purchase, self.owner)
        item = purchase.items.get()
        first = PurchaseService.receive(
            purchase=purchase, purchase_item=item, user=self.owner, quantity=4,
            batch_number='BATCH-1', expiry_date=date.today() + timedelta(days=90),
            cost_per_unit=Decimal('25.50'),
        )
        purchase.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(purchase.status, 'PARTIALLY_RECEIVED')
        self.assertEqual(item.received_quantity, 4)
        self.assertEqual(first.batch.quantity, 4)
        self.assertEqual(StockMovement.objects.get(reference_id=purchase.id).movement_type, 'RECEIVE')
        self.assertEqual(StockMovement.objects.get(reference_id=purchase.id).reference_type, 'PURCHASE')

        PurchaseService.receive(
            purchase=purchase, purchase_item=item, user=self.owner, quantity=6,
            batch_number='BATCH-1', expiry_date=date.today() + timedelta(days=90),
            cost_per_unit=Decimal('25.50'),
        )
        purchase.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(purchase.status, 'RECEIVED')
        self.assertEqual(item.received_quantity, 10)
        self.assertEqual(InventoryBatch.objects.get(batch_number='BATCH-1').quantity, 10)
        self.assertEqual(InventoryBatch.objects.get(batch_number='BATCH-1').cost_per_unit, Decimal('25.50'))
        self.assertEqual(PurchaseReceipt.objects.filter(purchase_item=item).count(), 2)
        self.assertTrue(PurchaseReceipt.objects.filter(purchase_item=item, cost_per_unit=Decimal('25.50')).exists())

    def test_gtin_base_receiving_converts_to_internal_quantity(self):
        _, pack, _ = self.configure_units_and_gtins()
        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)
        item = purchase.items.get()

        receipt = PurchaseService.receive(
            purchase=purchase,
            purchase_item=item,
            user=self.owner,
            quantity=5,
            gtin=pack.gtin,
            batch_number='PACK-BATCH',
            expiry_date=date.today() + timedelta(days=90),
            cost_per_unit=Decimal('5000.00'),
        )

        item.refresh_from_db()
        receipt.batch.refresh_from_db()
        self.assertEqual(receipt.quantity, 5)
        self.assertEqual(receipt.internal_quantity, 50)
        self.assertEqual(receipt.external_unit_role, 'BASE')
        self.assertEqual(receipt.gtin, pack.gtin)
        self.assertEqual(receipt.batch.quantity, 50)
        self.assertEqual(receipt.cost_per_unit, Decimal('5000.00'))
        self.assertEqual(receipt.batch.cost_per_unit, Decimal('500.00'))
        self.assertEqual(item.received_quantity, 5)
        self.assertEqual(item.received_internal_quantity, 50)
        movement = StockMovement.objects.get(reference_id=purchase.id)
        self.assertEqual(movement.quantity_change, 50)

    def test_gtin_sub_unit_receiving_adds_external_quantity_internally(self):
        _, _, strip = self.configure_units_and_gtins()
        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)
        item = purchase.items.get()

        receipt = PurchaseService.receive(
            purchase=purchase,
            purchase_item=item,
            user=self.owner,
            quantity=7,
            gtin=strip.gtin,
            batch_number='STRIP-BATCH',
            expiry_date=date.today() + timedelta(days=90),
            cost_per_unit=Decimal('500.00'),
        )

        receipt.batch.refresh_from_db()
        self.assertEqual(receipt.quantity, 7)
        self.assertEqual(receipt.internal_quantity, 7)
        self.assertEqual(receipt.external_unit_role, 'SUB_UNIT')
        self.assertEqual(receipt.batch.quantity, 7)
        self.assertEqual(receipt.cost_per_unit, Decimal('500.00'))
        self.assertEqual(receipt.batch.cost_per_unit, Decimal('500.00'))
        self.assertEqual(StockMovement.objects.get(reference_id=purchase.id).quantity_change, 7)

    def test_gtin_base_receiving_works_without_sub_unit(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_item,
            base_unit_name='Bottle',
        )
        base_gtin = self.make_gtin('0601234567892')
        base = MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=base_gtin,
            packaging_level='BOTTLE',
            conversion_factor=999,
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=base,
            unit_role='BASE',
        )
        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)

        receipt = PurchaseService.receive(
            purchase=purchase,
            purchase_item=purchase.items.get(),
            user=self.owner,
            quantity=3,
            gtin=base.gtin,
            batch_number='BOTTLE-BATCH',
            expiry_date=date.today() + timedelta(days=90),
            cost_per_unit=Decimal('25.50'),
        )

        receipt.batch.refresh_from_db()
        self.assertEqual(receipt.internal_quantity, 3)
        self.assertEqual(receipt.batch.quantity, 3)
        self.assertEqual(receipt.cost_per_unit, Decimal('25.50'))
        self.assertEqual(receipt.batch.cost_per_unit, Decimal('25.50'))

    def test_pack_and_strip_receipts_merge_using_internal_cost(self):
        _, pack, strip = self.configure_units_and_gtins()
        purchase = self.create_purchase(quantity_ordered=20)
        PurchaseService.submit(purchase, self.owner)
        item = purchase.items.get()
        expiry_date = date.today() + timedelta(days=90)

        pack_receipt = PurchaseService.receive(
            purchase=purchase,
            purchase_item=item,
            user=self.owner,
            quantity=5,
            gtin=pack.gtin,
            batch_number='SHARED-BATCH',
            expiry_date=expiry_date,
            cost_per_unit=Decimal('5000.00'),
        )
        strip_receipt = PurchaseService.receive(
            purchase=purchase,
            purchase_item=item,
            user=self.owner,
            quantity=7,
            gtin=strip.gtin,
            batch_number='SHARED-BATCH',
            expiry_date=expiry_date,
            cost_per_unit=Decimal('500.00'),
        )

        batch = InventoryBatch.objects.get(batch_number='SHARED-BATCH')
        item.refresh_from_db()
        self.assertEqual(pack_receipt.cost_per_unit, Decimal('5000.00'))
        self.assertEqual(strip_receipt.cost_per_unit, Decimal('500.00'))
        self.assertEqual(batch.quantity, 57)
        self.assertEqual(batch.cost_per_unit, Decimal('500.00'))
        self.assertEqual(item.received_quantity, 12)
        self.assertEqual(item.received_internal_quantity, 57)
        self.assertEqual(
            sum(StockMovement.objects.filter(reference_id=purchase.id).values_list('quantity_change', flat=True)),
            57,
        )

    def test_batch_merge_rejects_different_internal_cost_and_rolls_back_receipt(self):
        _, pack, strip = self.configure_units_and_gtins()
        purchase = self.create_purchase(quantity_ordered=20)
        PurchaseService.submit(purchase, self.owner)
        item = purchase.items.get()
        expiry_date = date.today() + timedelta(days=90)

        PurchaseService.receive(
            purchase=purchase,
            purchase_item=item,
            user=self.owner,
            quantity=5,
            gtin=pack.gtin,
            batch_number='COST-MISMATCH',
            expiry_date=expiry_date,
            cost_per_unit=Decimal('5000.00'),
        )
        with self.assertRaisesMessage(ValueError, 'Existing batch expiry date and cost cannot change'):
            PurchaseService.receive(
                purchase=purchase,
                purchase_item=item,
                user=self.owner,
                quantity=7,
                gtin=strip.gtin,
                batch_number='COST-MISMATCH',
                expiry_date=expiry_date,
                cost_per_unit=Decimal('510.00'),
            )

        batch = InventoryBatch.objects.get(batch_number='COST-MISMATCH')
        item.refresh_from_db()
        self.assertEqual(batch.quantity, 50)
        self.assertEqual(batch.cost_per_unit, Decimal('500.00'))
        self.assertEqual(item.received_quantity, 5)
        self.assertEqual(item.received_internal_quantity, 50)
        self.assertEqual(PurchaseReceipt.objects.filter(purchase_item=item).count(), 1)
        self.assertEqual(StockMovement.objects.filter(reference_id=purchase.id).count(), 1)

    def test_unrepresentable_internal_cost_is_rejected_without_receiving(self):
        _, pack, _ = self.configure_units_and_gtins(conversion=3)
        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)
        item = purchase.items.get()
        expiry_date = date.today() + timedelta(days=90)

        with self.assertRaisesMessage(ValueError, 'cannot be represented exactly'):
            PurchaseService.receive(
                purchase=purchase,
                purchase_item=item,
                user=self.owner,
                quantity=1,
                gtin=pack.gtin,
                batch_number='UNREPRESENTABLE-COST',
                expiry_date=expiry_date,
                cost_per_unit=Decimal('1.00'),
            )

        item.refresh_from_db()
        self.assertEqual(item.received_quantity, 0)
        self.assertEqual(item.received_internal_quantity, 0)
        self.assertFalse(InventoryBatch.objects.filter(batch_number='UNREPRESENTABLE-COST').exists())
        self.assertFalse(PurchaseReceipt.objects.filter(purchase_item=item).exists())
        self.assertFalse(StockMovement.objects.filter(reference_id=purchase.id).exists())

    def test_gtin_sub_unit_is_rejected_without_sub_unit_configuration(self):
        PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_item,
            base_unit_name='Bottle',
        )
        strip_gtin = self.make_gtin('0601234567893')
        MedicinePackagingGTINSubmission.objects.create(
            medicine=self.medicine,
            gtin=strip_gtin,
            packaging_description='Private strip',
            intended_unit_role='SUB_UNIT',
            pharmacy=self.pharmacy,
            submitted_by=self.owner,
        )
        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)

        with self.assertRaisesMessage(ValueError, 'does not have a configured sub-unit'):
            PurchaseService.receive(
                purchase=purchase,
                purchase_item=purchase.items.get(),
                user=self.owner,
                quantity=7,
                gtin=strip_gtin,
                batch_number='INVALID-BATCH',
                expiry_date=date.today() + timedelta(days=90),
                cost_per_unit=Decimal('25.50'),
            )

        self.assertFalse(InventoryBatch.objects.filter(batch_number='INVALID-BATCH').exists())
        self.assertFalse(StockMovement.objects.filter(reference_id=purchase.id).exists())

    def test_gtin_for_another_medicine_is_rejected(self):
        other_medicine = Medicine.objects.create(
            generic_name='Other Medicine',
            strength='100mg',
            dosage_form='TABLET',
        )
        other_inventory = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=other_medicine,
            selling_price=Decimal('50.00'),
        )
        other_configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=other_inventory,
            base_unit_name='Pack',
        )
        other_gtin = self.make_gtin('0601234567895')
        other_pack = MedicinePackaging.objects.create(
            medicine=other_medicine,
            gtin=other_gtin,
            packaging_level='PACK',
            conversion_factor=10,
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=other_configuration,
            packaging=other_pack,
            unit_role='BASE',
        )

        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)

        with self.assertRaisesMessage(ValueError, 'different medicine'):
            PurchaseService.receive(
                purchase=purchase,
                purchase_item=purchase.items.get(),
                user=self.owner,
                quantity=1,
                gtin=other_pack.gtin,
                batch_number='WRONG-MEDICINE',
                expiry_date=date.today() + timedelta(days=90),
                cost_per_unit=Decimal('25.50'),
            )

        self.assertFalse(InventoryBatch.objects.filter(batch_number='WRONG-MEDICINE').exists())

    def test_blocked_private_gtin_is_rejected_for_receiving(self):
        submission = MedicinePackagingGTINSubmission.objects.create(
            medicine=self.medicine,
            gtin=self.make_gtin('0601234567894'),
            packaging_description='Private pack',
            intended_unit_role='BASE',
            pharmacy=self.pharmacy,
            submitted_by=self.owner,
            local_use_status='BLOCKED',
            blocked_reason='Serious discrepancy',
        )
        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)

        with self.assertRaisesRegex(ValueError, 'blocked'):
            PurchaseService.receive(
                purchase=purchase,
                purchase_item=purchase.items.get(),
                user=self.owner,
                quantity=1,
                gtin=submission.gtin,
                batch_number='BLOCKED-BATCH',
                expiry_date=date.today() + timedelta(days=90),
                cost_per_unit=Decimal('25.50'),
            )

        self.assertFalse(InventoryBatch.objects.filter(batch_number='BLOCKED-BATCH').exists())

    def test_private_gtin_from_another_pharmacy_is_rejected(self):
        private_gtin = self.make_gtin('0601234567896')
        MedicinePackagingGTINSubmission.objects.create(
            medicine=self.medicine,
            gtin=private_gtin,
            packaging_description='Other pharmacy private pack',
            intended_unit_role='BASE',
            pharmacy=self.other_pharmacy,
            submitted_by=self.other_owner,
        )
        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)

        with self.assertRaisesRegex(ValueError, 'No active shared or private GTIN'):
            PurchaseService.receive(
                purchase=purchase,
                purchase_item=purchase.items.get(),
                user=self.owner,
                quantity=1,
                gtin=private_gtin,
                batch_number='OTHER-PRIVATE',
                expiry_date=date.today() + timedelta(days=90),
                cost_per_unit=Decimal('25.50'),
            )

        self.assertFalse(InventoryBatch.objects.filter(batch_number='OTHER-PRIVATE').exists())

    def test_over_receiving_does_not_mutate_batch_or_movement(self):
        purchase = self.create_purchase()
        PurchaseService.submit(purchase, self.owner)
        item = purchase.items.get()
        with self.assertRaisesMessage(ValueError, 'exceeds remaining quantity'):
            PurchaseService.receive(
                purchase=purchase, purchase_item=item, user=self.owner, quantity=11,
                batch_number='TOO-MUCH', expiry_date=date.today() + timedelta(days=90),
                cost_per_unit=Decimal('25.50'),
            )
        self.assertFalse(InventoryBatch.objects.filter(batch_number='TOO-MUCH').exists())
        self.assertFalse(StockMovement.objects.filter(reference_id=purchase.id).exists())

    def test_unverified_pharmacy_cannot_create_purchase(self):
        self.pharmacy.verification_status = 'DRAFT'
        self.pharmacy.save(update_fields=('verification_status',))
        with self.assertRaisesMessage(ValueError, 'VERIFIED'):
            self.create_purchase()

    def test_staff_is_not_granted_procurement_write_permission(self):
        request = type('Request', (), {'user': self.staff})()
        self.assertFalse(CanManageProcurement().has_permission(request, None))

    def test_membership_is_required_for_manager_scope(self):
        from django.contrib.auth import get_user_model
        manager = get_user_model().objects.create_user(email='manager@example.com', password='pass', role='PHARMACY_MANAGER')
        self.assertEqual(list(scoped_supplier_queryset(manager)), [])
        PharmacyMembership.objects.create(pharmacy=self.pharmacy, user=manager, role='PHARMACY_MANAGER', status='APPROVED', approved_by=self.owner)
        self.assertEqual(list(scoped_supplier_queryset(manager)), [self.supplier])
