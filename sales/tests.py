"""
Comprehensive tests for Sales/Dispensing functionality.

Test cases cover:
1. Sale creation and lifecycle
2. Sale items and pricing
3. Stock availability and allocation
4. FEFO batch allocation
5. Concurrent sale handling
6. Completion and stock reduction
7. Void/reversal
8. Permissions and cross-pharmacy security
9. Financial calculations
10. Immutable records
"""

from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

from django.db import close_old_connections, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from pharmacy.models import PharmacyBrand, PharmacyMembership
from medicine.models import Medicine
from inventory.models import (
    InventoryBatch,
    PharmacyInventoryItem,
    PharmacyInventoryUnitConfiguration,
    PharmacyPackagingPrice,
)
from sales.models import (
    Sale, SaleItem, SaleItemBatchAllocation, Customer, CustomerLedgerEntry,
    CustomerPayment, StockMovement,
)
from sales.serializers import (
    CustomerSerializer,
    SaleDetailSerializer,
    SaleItemCreateUpdateSerializer,
)
from sales.services import SaleCompletionService, SaleVoidService, FEFOBatchAllocator, generate_receipt_number

User = get_user_model()


class SaleCreationTestCase(TestCase):
    """Test suite for creating sales"""
    
    def setUp(self):
        """Set up test fixtures"""
        # Create users
        self.owner = User.objects.create_user(
            email='owner@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        self.owner.is_approved = True
        self.owner.is_active = True
        self.owner.save()
        
        # Create pharmacy (VERIFIED)
        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Test Pharmacy',
            brand_name='Test Pharmacy',
            verification_status='VERIFIED'
        )
    
    def test_authorized_user_can_create_sale_draft(self):
        """Test 1: Authorized user can create a sale draft"""
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner
        )
        
        self.assertEqual(sale.status, 'DRAFT')
        self.assertEqual(sale.pharmacy, self.pharmacy)
        self.assertEqual(sale.created_by, self.owner)
    
    def test_sale_belongs_to_correct_pharmacy(self):
        """Test 2: Sale belongs to the correct PharmacyBrand"""
        # Create another owner
        owner2 = User.objects.create_user(
            email='owner2@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        owner2.is_approved = True
        owner2.save()
        
        pharmacy2 = PharmacyBrand.objects.create(
            owner=owner2,
            legal_name='Pharmacy 2',
            brand_name='Pharmacy 2',
            verification_status='VERIFIED'
        )
        
        # Create sale for pharmacy 2
        sale = Sale.objects.create(
            pharmacy=pharmacy2,
            receipt_number=generate_receipt_number(pharmacy2.id),
            status='DRAFT',
            created_by=owner2
        )
        
        self.assertEqual(sale.pharmacy, pharmacy2)
        self.assertNotEqual(sale.pharmacy, self.pharmacy)
    
    def test_draft_sale_does_not_decrease_stock(self):
        """Test 4: Draft sale does not decrease stock"""
        # Create medicine and inventory
        medicine = Medicine.objects.create(
            generic_name='Paracetamol',
            strength='500mg',
            dosage_form='TABLET'
        )
        
        inventory_item = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=medicine,
            selling_price=Decimal('100.00'),
            status='ACTIVE'
        )
        
        batch = InventoryBatch.objects.create(
            inventory_item=inventory_item,
            batch_number='BATCH001',
            quantity=100,
            expiry_date=timezone.now().date() + timezone.timedelta(days=365)
        )
        
        initial_quantity = batch.quantity
        
        # Create draft sale
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner
        )
        
        SaleItem.objects.create(
            sale=sale,
            inventory_item=inventory_item,
            quantity=10,
            unit_price=Decimal('100.00'),
            line_total=Decimal('1000.00')
        )
        
        # Batch quantity should not change
        batch.refresh_from_db()
        self.assertEqual(batch.quantity, initial_quantity)


class SaleItemTestCase(TestCase):
    """Test suite for sale items"""
    
    def setUp(self):
        """Set up test fixtures"""
        self.owner = User.objects.create_user(
            email='owner@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        self.owner.is_approved = True
        self.owner.save()
        
        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Test Pharmacy',
            brand_name='Test Pharmacy',
            verification_status='VERIFIED'
        )
        
        # Create medicine and inventory
        self.medicine = Medicine.objects.create(
            generic_name='Paracetamol',
            strength='500mg',
            dosage_form='TABLET'
        )
        
        self.inventory = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=self.medicine,
            selling_price=Decimal('100.00'),
            status='ACTIVE'
        )
        
        self.sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner
        )

    def validate_sale_item(self, payload):
        serializer = SaleItemCreateUpdateSerializer(
            data=payload,
            context={'sale_id': self.sale.id, 'pharmacy': self.pharmacy},
        )
        with transaction.atomic():
            serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    def test_legacy_sale_item_keeps_inventory_price_and_quantity(self):
        validated = self.validate_sale_item({
            'inventory_item_id': str(self.inventory.id),
            'quantity': 3,
        })

        self.assertEqual(validated['unit_price'], Decimal('100.00'))
        self.assertEqual(validated['internal_quantity'], 3)
        self.assertEqual(validated['resolved_unit_role'], '')
        self.assertEqual(validated['conversion_factor'], None)

    def test_simple_inventory_sale_uses_normal_price_and_deducts_ordinary_stock(self):
        batch = InventoryBatch.objects.create(
            inventory_item=self.inventory,
            batch_number='SIMPLE-SALE-LOT',
            quantity=5,
            expiry_date=timezone.now().date() + timezone.timedelta(days=30),
        )
        validated = self.validate_sale_item({
            'inventory_item_id': str(self.inventory.id),
            'quantity': 2,
        })
        sale_item = SaleItem.objects.create(
            sale=self.sale,
            inventory_item=validated['inventory_item_id'],
            quantity=validated['quantity'],
            internal_quantity=validated['internal_quantity'],
            unit_role=validated['resolved_unit_role'],
            unit_name=validated['unit_name'],
            conversion_factor=validated['conversion_factor'],
            unit_price=validated['unit_price'],
            line_discount=validated['line_discount'],
            line_total=validated['line_total'],
        )

        self.assertEqual(sale_item.unit_price, Decimal('100.00'))
        self.assertEqual(sale_item.internal_quantity, 2)
        SaleCompletionService.complete_sale(self.sale, self.owner)

        batch.refresh_from_db()
        self.assertEqual(batch.quantity, 3)
        self.assertEqual(
            StockMovement.objects.get(sale_item=sale_item).quantity_change,
            -2,
        )

    def test_simple_inventory_sale_rejects_insufficient_stock_at_checkout(self):
        batch = InventoryBatch.objects.create(
            inventory_item=self.inventory,
            batch_number='SIMPLE-INSUFFICIENT-LOT',
            quantity=2,
            expiry_date=timezone.now().date() + timezone.timedelta(days=30),
        )
        validated = self.validate_sale_item({
            'inventory_item_id': str(self.inventory.id),
            'quantity': 3,
        })
        SaleItem.objects.create(
            sale=self.sale,
            inventory_item=validated['inventory_item_id'],
            quantity=validated['quantity'],
            internal_quantity=validated['internal_quantity'],
            unit_price=validated['unit_price'],
            line_total=validated['line_total'],
        )

        with self.assertRaisesRegex(ValueError, 'Insufficient stock'):
            SaleCompletionService.complete_sale(self.sale, self.owner)

        batch.refresh_from_db()
        self.assertEqual(batch.quantity, 2)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.status, 'DRAFT')

    def test_base_and_subunit_roles_use_pharmacy_prices_and_external_discount(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory,
            unit_role='BASE',
            selling_price=Decimal('5000.00'),
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory,
            unit_role='SUB_UNIT',
            selling_price=Decimal('550.00'),
        )

        base = self.validate_sale_item({
            'inventory_item_id': str(self.inventory.id),
            'quantity': 2,
            'unit_role': 'BASE',
            'line_discount': '100.00',
        })
        sub_unit = self.validate_sale_item({
            'inventory_item_id': str(self.inventory.id),
            'quantity': 3,
            'unit_role': 'SUB_UNIT',
        })

        self.assertEqual(base['unit_price'], Decimal('5000.00'))
        self.assertEqual(base['internal_quantity'], 20)
        self.assertEqual(base['resolved_unit_role'], 'BASE')
        self.assertEqual(base['unit_name'], configuration.base_unit_name)
        self.assertEqual(base['conversion_factor'], 10)
        self.assertEqual(base['line_total'], Decimal('9900.00'))
        self.assertEqual(sub_unit['unit_price'], Decimal('550.00'))
        self.assertEqual(sub_unit['internal_quantity'], 3)
        self.assertEqual(sub_unit['resolved_unit_role'], 'SUB_UNIT')
        self.assertEqual(sub_unit['unit_name'], configuration.sub_unit_name)
        self.assertEqual(sub_unit['conversion_factor'], 1)
        self.assertEqual(sub_unit['line_total'], Decimal('1650.00'))

    def test_configured_role_without_active_price_is_rejected(self):
        PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )

        serializer = SaleItemCreateUpdateSerializer(
            data={
                'inventory_item_id': str(self.inventory.id),
                'quantity': 1,
                'unit_role': 'BASE',
            },
            context={'sale_id': self.sale.id, 'pharmacy': self.pharmacy},
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn('No active positive selling price', str(serializer.errors['unit_role']))

    def test_subunit_role_requires_configured_subunit(self):
        PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory,
            base_unit_name='Bottle',
        )

        serializer = SaleItemCreateUpdateSerializer(
            data={
                'inventory_item_id': str(self.inventory.id),
                'quantity': 1,
                'unit_role': 'SUB_UNIT',
            },
            context={'sale_id': self.sale.id, 'pharmacy': self.pharmacy},
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn('no configured sub-unit', str(serializer.errors['unit_role']))
    
    def test_sale_can_contain_multiple_items(self):
        """Test 5: Sale can contain multiple items"""
        item1 = SaleItem.objects.create(
            sale=self.sale,
            inventory_item=self.inventory,
            quantity=5,
            unit_price=Decimal('100.00'),
            line_total=Decimal('500.00')
        )
        
        item2 = SaleItem.objects.create(
            sale=self.sale,
            inventory_item=self.inventory,
            quantity=3,
            unit_price=Decimal('100.00'),
            line_total=Decimal('300.00')
        )
        
        self.assertEqual(self.sale.items.count(), 2)
    
    def test_sale_item_stores_transaction_time_price(self):
        """Test 7: SaleItem stores the transaction-time unit price"""
        # Create item with current price
        item = SaleItem.objects.create(
            sale=self.sale,
            inventory_item=self.inventory,
            quantity=5,
            unit_price=Decimal('100.00'),
            line_total=Decimal('500.00')
        )
        
        # Change inventory price
        self.inventory.selling_price = Decimal('150.00')
        self.inventory.save()
        
        # Item should still have old price
        item.refresh_from_db()
        self.assertEqual(item.unit_price, Decimal('100.00'))


class CustomerLedgerSerializerTestCase(TestCase):
    """Customer ledger fields should be exposed from the real sales totals."""

    def setUp(self):
        self.owner = User.objects.create_user(
            email='owner-ledger@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        self.owner.is_approved = True
        self.owner.is_active = True
        self.owner.save()

        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Ledger Pharmacy',
            brand_name='Ledger Pharmacy',
            verification_status='VERIFIED'
        )

        self.customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Ada',
            last_name='Adebayo',
            phone_number='08031234567',
            email='ada@example.com',
            customer_type='REGISTERED',
        )

    def test_serializer_exposes_customer_ledger_totals(self):
        sale_one = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=self.customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            subtotal=Decimal('600.00'),
            total=Decimal('600.00'),
            amount_paid=Decimal('200.00'),
            payment_status='PARTIAL',
            created_by=self.owner,
            sold_by=self.owner,
        )

        sale_two = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=self.customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            subtotal=Decimal('400.00'),
            total=Decimal('400.00'),
            amount_paid=Decimal('400.00'),
            payment_status='PAID',
            created_by=self.owner,
            sold_by=self.owner,
        )

        data = CustomerSerializer(self.customer).data

        self.assertEqual(data['total_sales'], '1000.00')
        self.assertEqual(data['total_paid'], '600.00')
        self.assertEqual(data['outstanding_balance'], '400.00')
        self.assertEqual(data['sales_count'], 2)


class StockAvailabilityTestCase(TestCase):
    """Test suite for stock availability"""
    
    def setUp(self):
        """Set up test fixtures"""
        self.owner = User.objects.create_user(
            email='owner@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        self.owner.is_approved = True
        self.owner.save()
        
        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Test Pharmacy',
            brand_name='Test Pharmacy',
            verification_status='VERIFIED'
        )
        
        self.medicine = Medicine.objects.create(
            generic_name='Paracetamol',
            strength='500mg',
            dosage_form='TABLET'
        )
        
        self.inventory = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=self.medicine,
            selling_price=Decimal('100.00'),
            status='ACTIVE'
        )
    
    def test_expired_stock_cannot_be_consumed(self):
        """Test 14: Expired batches cannot be consumed"""
        # Create expired batch
        expired_batch = InventoryBatch.objects.create(
            inventory_item=self.inventory,
            batch_number='EXPIRED',
            quantity=100,
            expiry_date=timezone.now().date() - timezone.timedelta(days=1)
        )
        
        # Try to allocate
        with self.assertRaises(ValueError):
            FEFOBatchAllocator.allocate_batches(self.inventory, 10)


class FEFOBatchAllocationTestCase(TestCase):
    """Test suite for FEFO batch allocation"""
    
    def setUp(self):
        """Set up test fixtures"""
        self.owner = User.objects.create_user(
            email='owner@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        self.owner.is_approved = True
        self.owner.save()
        
        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Test Pharmacy',
            brand_name='Test Pharmacy',
            verification_status='VERIFIED'
        )
        
        self.medicine = Medicine.objects.create(
            generic_name='Paracetamol',
            strength='500mg',
            dosage_form='TABLET'
        )
        
        self.inventory = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=self.medicine,
            selling_price=Decimal('100.00'),
            status='ACTIVE'
        )
    
    def test_earliest_expiry_batch_consumed_first(self):
        """Test 16: Earliest valid expiry batch is consumed first"""
        today = timezone.now().date()
        
        batch_a = InventoryBatch.objects.create(
            inventory_item=self.inventory,
            batch_number='BATCH_A',
            quantity=50,
            expiry_date=today + timezone.timedelta(days=30)
        )
        
        batch_b = InventoryBatch.objects.create(
            inventory_item=self.inventory,
            batch_number='BATCH_B',
            quantity=100,
            expiry_date=today + timezone.timedelta(days=365)
        )
        
        # Allocate 40 units
        allocations = FEFOBatchAllocator.allocate_batches(self.inventory, 40)
        
        # Should use only batch A (earlier expiry)
        self.assertEqual(len(allocations), 1)
        self.assertEqual(allocations[0][0].id, batch_a.id)
        self.assertEqual(allocations[0][1], 40)


class SaleCompletionTestCase(TransactionTestCase):
    """Test suite for completing sales"""
    
    def setUp(self):
        """Set up test fixtures"""
        self.owner = User.objects.create_user(
            email='owner@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        self.owner.is_approved = True
        self.owner.save()
        
        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Test Pharmacy',
            brand_name='Test Pharmacy',
            verification_status='VERIFIED'
        )
        
        self.medicine = Medicine.objects.create(
            generic_name='Paracetamol',
            strength='500mg',
            dosage_form='TABLET'
        )
        
        self.inventory = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=self.medicine,
            selling_price=Decimal('100.00'),
            status='ACTIVE'
        )
        
        self.batch = InventoryBatch.objects.create(
            inventory_item=self.inventory,
            batch_number='BATCH001',
            quantity=100,
            expiry_date=timezone.now().date() + timezone.timedelta(days=365)
        )
    
    def test_completing_sale_decreases_batch_quantity(self):
        """Test 9: Completing a sale decreases batch quantity"""
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner
        )
        
        item = SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=20,
            unit_price=Decimal('100.00'),
            line_total=Decimal('2000.00')
        )
        
        initial_quantity = self.batch.quantity
        
        # Complete sale
        SaleCompletionService.complete_sale(sale, self.owner)
        
        # Batch quantity should decrease
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.quantity, initial_quantity - 20)

    def test_base_sale_uses_saved_internal_quantity_for_fefo_and_void(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory,
            unit_role='BASE',
            selling_price=Decimal('5000.00'),
        )
        early_batch = InventoryBatch.objects.create(
            inventory_item=self.inventory,
            batch_number='EARLY-BATCH',
            quantity=15,
            expiry_date=timezone.now().date() + timezone.timedelta(days=30),
        )
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner,
        )
        serializer = SaleItemCreateUpdateSerializer(
            data={
                'inventory_item_id': str(self.inventory.id),
                'quantity': 2,
                'unit_role': 'BASE',
                'line_discount': '100.00',
            },
            context={'sale_id': sale.id, 'pharmacy': self.pharmacy},
        )
        with transaction.atomic():
            serializer.is_valid(raise_exception=True)
        item = SaleItem.objects.create(
            sale=sale,
            inventory_item=serializer.validated_data['inventory_item_id'],
            quantity=serializer.validated_data['quantity'],
            internal_quantity=serializer.validated_data['internal_quantity'],
            unit_role=serializer.validated_data['resolved_unit_role'],
            unit_name=serializer.validated_data['unit_name'],
            conversion_factor=serializer.validated_data['conversion_factor'],
            unit_price=serializer.validated_data['unit_price'],
            line_discount=serializer.validated_data['line_discount'],
            line_total=serializer.validated_data['line_total'],
        )

        configuration.sub_units_per_base = 5
        configuration.save()
        SaleCompletionService.complete_sale(sale, self.owner)

        self.assertEqual(item.quantity, 2)
        self.assertEqual(item.internal_quantity, 20)
        self.assertEqual(item.conversion_factor, 10)
        self.assertEqual(item.unit_price, Decimal('5000.00'))
        allocations = list(item.batch_allocations_rel.order_by('created_at'))
        self.assertEqual(
            [(allocation.batch_id, allocation.quantity) for allocation in allocations],
            [(early_batch.id, 15), (self.batch.id, 5)],
        )
        self.assertEqual(
            sum(
                movement.quantity_change
                for movement in StockMovement.objects.filter(sale=sale, movement_type='SALE')
            ),
            -20,
        )

        SaleVoidService.void_sale(sale, self.owner, 'Restore exact pack sale allocations')
        early_batch.refresh_from_db()
        self.batch.refresh_from_db()
        self.assertEqual(early_batch.quantity, 15)
        self.assertEqual(self.batch.quantity, 100)
        self.assertEqual(
            sum(
                movement.quantity_change
                for movement in StockMovement.objects.filter(sale=sale, movement_type='VOID')
            ),
            20,
        )

    def test_internal_stock_shortage_rolls_back_base_sale(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner,
        )
        item = SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=11,
            internal_quantity=110,
            unit_role='BASE',
            unit_name='Pack',
            conversion_factor=10,
            unit_price=Decimal('5000.00'),
            line_total=Decimal('55000.00'),
        )

        with self.assertRaisesRegex(ValueError, 'Insufficient stock'):
            SaleCompletionService.complete_sale(sale, self.owner)

        self.batch.refresh_from_db()
        sale.refresh_from_db()
        self.assertEqual(sale.status, 'DRAFT')
        self.assertEqual(self.batch.quantity, 100)
        self.assertFalse(item.batch_allocations_rel.exists())
        self.assertFalse(StockMovement.objects.filter(sale=sale).exists())

    def test_subunit_sale_deducts_subunits_directly(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner,
        )
        item = SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=3,
            internal_quantity=3,
            unit_role='SUB_UNIT',
            unit_name='Strip',
            conversion_factor=1,
            unit_price=Decimal('550.00'),
            line_total=Decimal('1650.00'),
        )

        SaleCompletionService.complete_sale(sale, self.owner)

        self.batch.refresh_from_db()
        self.assertEqual(self.batch.quantity, 97)
        self.assertEqual(item.batch_allocations_rel.get().quantity, 3)
        self.assertEqual(
            StockMovement.objects.get(sale=sale, movement_type='SALE').quantity_change,
            -3,
        )

    def test_credit_sale_ledger_uses_requested_payment_amount(self):
        for paid, expected_outstanding, expected_balance, expected_status in (
            (Decimal('0.00'), Decimal('1050.00'), Decimal('1600.00'), 'PENDING'),
            (Decimal('500.00'), Decimal('550.00'), Decimal('1100.00'), 'PARTIAL'),
            (Decimal('1050.00'), Decimal('0.00'), Decimal('550.00'), 'PAID'),
        ):
            with self.subTest(paid=paid):
                customer = Customer.objects.create(
                    pharmacy=self.pharmacy,
                    first_name='Credit',
                    customer_type='REGISTERED',
                )
                prior_sale = Sale.objects.create(
                    pharmacy=self.pharmacy,
                    customer=customer,
                    receipt_number=generate_receipt_number(self.pharmacy.id),
                    status='COMPLETED',
                    subtotal=Decimal('550.00'),
                    total=Decimal('550.00'),
                    payment_method='DEBT',
                    payment_status='PARTIAL',
                    amount_paid=Decimal('0.00'),
                    sold_by=self.owner,
                )
                CustomerLedgerEntry.objects.create(
                    customer=customer,
                    pharmacy=self.pharmacy,
                    sale=prior_sale,
                    entry_type='CREDIT_SALE',
                    amount=Decimal('550.00'),
                    balance_after=Decimal('550.00'),
                )
                sale = Sale.objects.create(
                    pharmacy=self.pharmacy,
                    customer=customer,
                    receipt_number=generate_receipt_number(self.pharmacy.id),
                    status='DRAFT',
                    subtotal=Decimal('1050.00'),
                    total=Decimal('1050.00'),
                    payment_method='DEBT',
                    payment_status='PARTIAL',
                    amount_paid=paid,
                    created_by=self.owner,
                )
                SaleItem.objects.create(
                    sale=sale,
                    inventory_item=self.inventory,
                    quantity=1,
                    unit_price=Decimal('1050.00'),
                    line_total=Decimal('1050.00'),
                )

                SaleCompletionService.complete_sale(sale, self.owner)

                sale.refresh_from_db()
                ledger_entry = sale.ledger_entries.get(entry_type='CREDIT_SALE') if expected_outstanding else None
                self.assertEqual(sale.remaining_balance, expected_outstanding)
                self.assertEqual(sale.payment_status, expected_status)
                if ledger_entry:
                    self.assertEqual(ledger_entry.amount, expected_outstanding)
                    self.assertEqual(ledger_entry.balance_after, expected_balance)
                self.assertEqual(customer.outstanding_balance, expected_balance)

    def test_completion_recalculates_sale_total_from_persisted_items(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Walk-in',
            customer_type='WALK_IN',
        )
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            subtotal=Decimal('550.00'),
            discount=Decimal('0.00'),
            tax=Decimal('0.00'),
            total=Decimal('550.00'),
            payment_method='DEBT',
            payment_status='PARTIAL',
            amount_paid=Decimal('0.00'),
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('1050.00'),
            line_total=Decimal('1050.00'),
        )

        SaleCompletionService.complete_sale(sale, self.owner)

        sale.refresh_from_db()
        ledger_entry = sale.ledger_entries.get(entry_type='CREDIT_SALE')
        self.assertEqual(sale.subtotal, Decimal('1050.00'))
        self.assertEqual(sale.total, Decimal('1050.00'))
        self.assertEqual(sale.amount_paid, Decimal('0.00'))
        self.assertEqual(sale.remaining_balance, Decimal('1050.00'))
        self.assertEqual(ledger_entry.amount, Decimal('1050.00'))
        self.assertEqual(ledger_entry.balance_after, Decimal('1050.00'))
        self.assertFalse(
            customer.ledger_entries.filter(entry_type='OPENING_BALANCE').exists()
        )
        self.assertEqual(customer.outstanding_balance, Decimal('1050.00'))

    def test_existing_legacy_debt_is_opened_before_new_credit_sale(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Legacy debt',
            customer_type='REGISTERED',
        )
        historical_sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            total=Decimal('120.00'),
            amount_paid=Decimal('40.00'),
            payment_method='DEBT',
            payment_status='PARTIAL',
            sold_by=self.owner,
        )
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            payment_method='DEBT',
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('30.00'),
            line_total=Decimal('30.00'),
        )

        SaleCompletionService.complete_sale(sale, self.owner)

        historical_sale.refresh_from_db()
        opening = customer.ledger_entries.get(entry_type='OPENING_BALANCE')
        credit_sale = sale.ledger_entries.get(entry_type='CREDIT_SALE')
        self.assertEqual(opening.amount, Decimal('80.00'))
        self.assertEqual(opening.balance_after, Decimal('80.00'))
        self.assertEqual(credit_sale.amount, Decimal('30.00'))
        self.assertEqual(credit_sale.balance_after, Decimal('110.00'))
        self.assertEqual(customer.outstanding_balance, Decimal('110.00'))
        self.assertEqual(historical_sale.total, Decimal('120.00'))
        self.assertEqual(historical_sale.amount_paid, Decimal('40.00'))
        self.assertEqual(historical_sale.status, 'COMPLETED')

    def test_zero_legacy_balance_does_not_create_opening_entry(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Settled history',
            customer_type='REGISTERED',
        )
        Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            total=Decimal('100.00'),
            amount_paid=Decimal('100.00'),
            payment_method='DEBT',
            payment_status='PAID',
            sold_by=self.owner,
        )
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            payment_method='DEBT',
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('25.00'),
            line_total=Decimal('25.00'),
        )

        SaleCompletionService.complete_sale(sale, self.owner)

        credit_sale = sale.ledger_entries.get(entry_type='CREDIT_SALE')
        self.assertFalse(
            customer.ledger_entries.filter(entry_type='OPENING_BALANCE').exists()
        )
        self.assertEqual(credit_sale.balance_after, Decimal('25.00'))
        self.assertEqual(customer.outstanding_balance, Decimal('25.00'))

    def test_opening_balance_initialization_is_idempotent(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Initialize twice',
            customer_type='REGISTERED',
        )
        Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            total=Decimal('90.00'),
            amount_paid=Decimal('0.00'),
            sold_by=self.owner,
        )

        first_balance = Customer.initialize_ledger(customer.pk, self.owner)
        second_balance = Customer.initialize_ledger(customer.pk, self.owner)

        self.assertEqual(first_balance, Decimal('90.00'))
        self.assertEqual(second_balance, Decimal('90.00'))
        self.assertEqual(
            customer.ledger_entries.filter(entry_type='OPENING_BALANCE').count(),
            1,
        )
        self.assertEqual(customer.outstanding_balance, Decimal('90.00'))

    def test_established_ledger_is_not_given_an_opening_entry(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Established ledger',
            customer_type='REGISTERED',
        )
        CustomerLedgerEntry.objects.create(
            customer=customer,
            pharmacy=self.pharmacy,
            entry_type='CREDIT_SALE',
            amount=Decimal('70.00'),
            balance_after=Decimal('70.00'),
        )

        balance = Customer.initialize_ledger(customer.pk, self.owner)

        self.assertEqual(balance, Decimal('70.00'))
        self.assertFalse(
            customer.ledger_entries.filter(entry_type='OPENING_BALANCE').exists()
        )
        self.assertEqual(customer.outstanding_balance, Decimal('70.00'))

    def test_sale_void_captures_legacy_balance_before_voiding_sale(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Legacy void',
            customer_type='REGISTERED',
        )
        other_sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            total=Decimal('40.00'),
            amount_paid=Decimal('0.00'),
            payment_method='DEBT',
            payment_status='PENDING',
            sold_by=self.owner,
        )
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            total=Decimal('100.00'),
            amount_paid=Decimal('25.00'),
            payment_method='DEBT',
            payment_status='PARTIAL',
            sold_by=self.owner,
        )
        item = SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('100.00'),
            line_total=Decimal('100.00'),
        )
        SaleItemBatchAllocation.objects.create(
            sale_item=item,
            batch=self.batch,
            quantity=1,
        )
        self.batch.quantity -= 1
        self.batch.save(update_fields=['quantity', 'updated_at'])

        SaleVoidService.void_sale(sale, self.owner, 'Legacy debt void')

        opening = customer.ledger_entries.get(entry_type='OPENING_BALANCE')
        void_entry = sale.ledger_entries.get(entry_type='VOID')
        other_sale.refresh_from_db()
        sale.refresh_from_db()
        self.assertEqual(opening.amount, Decimal('115.00'))
        self.assertEqual(opening.balance_after, Decimal('115.00'))
        self.assertEqual(void_entry.amount, Decimal('75.00'))
        self.assertEqual(void_entry.balance_after, Decimal('40.00'))
        self.assertEqual(customer.outstanding_balance, Decimal('40.00'))
        self.assertEqual(other_sale.total, Decimal('40.00'))
        self.assertEqual(other_sale.status, 'COMPLETED')
        self.assertEqual(sale.status, 'VOIDED')
        self.assertEqual(sale.amount_paid, Decimal('25.00'))

    @skipUnless(
        connection.features.has_select_for_update,
        'Concurrent row-locking test requires database SELECT FOR UPDATE support.',
    )
    def test_concurrent_initialization_creates_one_opening_entry(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Concurrent initialization',
            customer_type='REGISTERED',
        )
        Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            total=Decimal('125.00'),
            amount_paid=Decimal('0.00'),
            sold_by=self.owner,
        )
        barrier = Barrier(2)

        def initialize():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return Customer.initialize_ledger(customer.pk, self.owner)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: initialize(), range(2)))

        customer.refresh_from_db()
        self.assertEqual(results, [Decimal('125.00'), Decimal('125.00')])
        self.assertEqual(
            customer.ledger_entries.filter(entry_type='OPENING_BALANCE').count(),
            1,
        )
        self.assertEqual(customer.outstanding_balance, Decimal('125.00'))

    def test_explicit_full_payment_persists_total_as_amount_paid(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('100.00'),
            line_total=Decimal('100.00'),
        )

        SaleCompletionService.complete_sale(sale, self.owner, payment_status='PAID')

        sale.refresh_from_db()
        self.assertEqual(sale.total, Decimal('100.00'))
        self.assertEqual(sale.amount_paid, Decimal('100.00'))
        self.assertEqual(sale.remaining_balance, Decimal('0.00'))
        self.assertEqual(sale.payment_status, 'PAID')
        receipt = SaleDetailSerializer(sale).data
        self.assertEqual(receipt['receipt_number'], sale.receipt_number)
        self.assertEqual(receipt['total'], '100.00')
        self.assertEqual(receipt['amount_paid'], '100.00')
        self.assertEqual(receipt['remaining_balance'], '0.00')

    def test_completion_recalculates_line_total_from_quantity_and_unit_price(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner,
        )
        item = SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=2,
            unit_price=Decimal('100.00'),
            line_discount=Decimal('10.00'),
            line_total=Decimal('1.00'),
        )
        SaleCompletionService.complete_sale(sale, self.owner, amount_paid=Decimal('190.00'))
        sale.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(item.line_total, Decimal('190.00'))
        self.assertEqual(sale.subtotal, Decimal('200.00'))
        self.assertEqual(sale.total, Decimal('190.00'))

    def test_discounted_registered_customer_sale_records_net_debt_on_receipt(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Registered',
            customer_type='REGISTERED',
        )
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            subtotal=Decimal('0.00'),
            discount=Decimal('50.00'),
            total=Decimal('0.00'),
            payment_method='DEBT',
            amount_paid=Decimal('800.00'),
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('1050.00'),
            line_total=Decimal('1050.00'),
        )

        SaleCompletionService.complete_sale(sale, self.owner)

        sale.refresh_from_db()
        receipt = SaleDetailSerializer(sale).data
        self.assertEqual(sale.subtotal, Decimal('1050.00'))
        self.assertEqual(sale.total, Decimal('1000.00'))
        self.assertEqual(sale.amount_paid, Decimal('800.00'))
        self.assertEqual(sale.remaining_balance, Decimal('200.00'))
        self.assertEqual(sale.payment_status, 'PARTIAL')
        self.assertEqual(receipt['total'], '1000.00')
        self.assertEqual(receipt['amount_paid'], '800.00')
        self.assertEqual(receipt['remaining_balance'], '200.00')
        self.assertEqual(sale.ledger_entries.get(entry_type='CREDIT_SALE').amount, Decimal('200.00'))

    def test_payment_cannot_exceed_recalculated_total_and_completion_rolls_back(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('100.00'),
            line_total=Decimal('100.00'),
        )
        initial_quantity = self.batch.quantity

        with self.assertRaisesRegex(ValueError, 'between zero and the sale total'):
            SaleCompletionService.complete_sale(
                sale,
                self.owner,
                amount_paid=Decimal('100.01'),
            )

        sale.refresh_from_db()
        self.batch.refresh_from_db()
        self.assertEqual(sale.status, 'DRAFT')
        self.assertEqual(sale.amount_paid, Decimal('0.00'))
        self.assertEqual(self.batch.quantity, initial_quantity)

    def test_zero_paid_sale_is_pending_and_inconsistent_status_is_rejected(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('100.00'),
            line_total=Decimal('100.00'),
        )

        with self.assertRaisesRegex(ValueError, 'payment_status must be PENDING'):
            SaleCompletionService.complete_sale(
                sale,
                self.owner,
                payment_status='PARTIAL',
                amount_paid=Decimal('0.00'),
            )

        sale.refresh_from_db()
        self.assertEqual(sale.status, 'DRAFT')
        self.assertEqual(sale.payment_status, 'PENDING')

    def test_negative_amount_paid_is_rejected(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('100.00'),
            line_total=Decimal('100.00'),
        )

        with self.assertRaisesRegex(ValueError, 'between zero and the sale total'):
            SaleCompletionService.complete_sale(
                sale,
                self.owner,
                amount_paid=Decimal('-0.01'),
            )

        sale.refresh_from_db()
        self.assertEqual(sale.status, 'DRAFT')
        self.assertEqual(sale.amount_paid, Decimal('0.00'))

    def test_repeated_completion_does_not_duplicate_debt_or_stock_movements(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Repeat',
            customer_type='REGISTERED',
        )
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            payment_method='DEBT',
            created_by=self.owner,
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=1,
            unit_price=Decimal('100.00'),
            line_total=Decimal('100.00'),
        )
        initial_quantity = self.batch.quantity

        SaleCompletionService.complete_sale(sale, self.owner)
        with self.assertRaisesRegex(ValueError, 'not DRAFT'):
            SaleCompletionService.complete_sale(sale, self.owner)

        self.batch.refresh_from_db()
        sale.refresh_from_db()
        self.assertEqual(self.batch.quantity, initial_quantity - 1)
        self.assertEqual(sale.payment_status, 'PENDING')
        self.assertEqual(customer.outstanding_balance, Decimal('100.00'))
        self.assertEqual(sale.ledger_entries.filter(entry_type='CREDIT_SALE').count(), 1)
        self.assertEqual(StockMovement.objects.filter(sale=sale, movement_type='SALE').count(), 1)

    def test_inventory_failure_rolls_back_sale_stock_and_debt(self):
        customer = Customer.objects.create(
            pharmacy=self.pharmacy,
            first_name='Rollback',
            customer_type='REGISTERED',
        )
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            payment_method='DEBT',
            created_by=self.owner,
        )
        for quantity in (80, 40):
            SaleItem.objects.create(
                sale=sale,
                inventory_item=self.inventory,
                quantity=quantity,
                unit_price=Decimal('100.00'),
                line_total=Decimal(quantity * 100),
            )
        initial_quantity = self.batch.quantity

        with self.assertRaisesRegex(ValueError, 'Insufficient stock'):
            SaleCompletionService.complete_sale(sale, self.owner)

        sale.refresh_from_db()
        self.batch.refresh_from_db()
        self.assertEqual(sale.status, 'DRAFT')
        self.assertEqual(self.batch.quantity, initial_quantity)
        self.assertEqual(StockMovement.objects.filter(sale=sale).count(), 0)
        self.assertEqual(sale.ledger_entries.filter(entry_type='CREDIT_SALE').count(), 0)
        self.assertEqual(customer.outstanding_balance, Decimal('0.00'))

    def test_completing_sale_creates_stock_movement(self):
        """Test 10: Completing a sale creates SALE StockMovement"""
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner
        )
        
        item = SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=20,
            unit_price=Decimal('100.00'),
            line_total=Decimal('2000.00')
        )
        
        # Complete sale
        SaleCompletionService.complete_sale(sale, self.owner)
        
        # Verify stock movement created
        movements = StockMovement.objects.filter(sale=sale)
        self.assertGreater(movements.count(), 0)
        movement = movements.first()
        self.assertEqual(movement.movement_type, 'SALE')

    def test_voiding_sale_restores_stock_and_creates_reversal_movement(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            created_by=self.owner
        )
        SaleItem.objects.create(
            sale=sale,
            inventory_item=self.inventory,
            quantity=20,
            unit_price=Decimal('100.00'),
            line_total=Decimal('2000.00')
        )

        SaleCompletionService.complete_sale(sale, self.owner)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.quantity, 80)

        SaleVoidService.void_sale(sale, self.owner, 'Customer cancelled the purchase')

        self.batch.refresh_from_db()
        sale.refresh_from_db()
        self.assertEqual(self.batch.quantity, 100)
        self.assertEqual(sale.status, 'VOIDED')
        self.assertEqual(
            StockMovement.objects.filter(sale=sale, movement_type='VOID').count(),
            1,
        )


class UnverifiedPharmacyTestCase(TestCase):
    """Test suite for unverified pharmacy restrictions"""
    
    def test_unverified_pharmacy_cannot_perform_sales(self):
        """Test 38: Unverified pharmacy cannot perform normal sales"""
        unverified_owner = User.objects.create_user(
            email='unverified@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        unverified_owner.is_approved = True
        unverified_owner.save()
        
        unverified_pharmacy = PharmacyBrand.objects.create(
            owner=unverified_owner,
            legal_name='Unverified Pharmacy',
            brand_name='Unverified Pharmacy',
            verification_status='DRAFT'
        )
        
        sale = Sale.objects.create(
            pharmacy=unverified_pharmacy,
            receipt_number=generate_receipt_number(unverified_pharmacy.id),
            status='DRAFT',
            created_by=unverified_owner
        )
        
        # Try to complete should fail
        with self.assertRaises(ValueError):
            SaleCompletionService.validate_sale_completable(sale)


class CustomerCreditAndPaymentTestCase(TestCase):
    """Tests for debt aggregation and customer payment flows on real sale records."""

    def setUp(self):
        self.owner = User.objects.create_user(
            email='credit-owner@test.com',
            password='testpass123',
            role='PHARMACY_OWNER'
        )
        self.owner.is_approved = True
        self.owner.save()

        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Credit Pharmacy',
            brand_name='Credit Pharmacy',
            verification_status='VERIFIED'
        )

        self.customer = Customer.objects.create(
            first_name='Ada',
            last_name='Lovelace',
            phone_number='08012345678',
            email='ada@credit.test',
            pharmacy=self.pharmacy,
            customer_type='REGISTERED',
        )

    def _create_credit_sale(self, total=Decimal('5000.00')):
        return Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=self.customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            subtotal=total,
            discount=Decimal('0.00'),
            tax=Decimal('0.00'),
            total=total,
            payment_status='PENDING',
            payment_method='DEBT',
            amount_paid=Decimal('0.00'),
            sold_by=self.owner,
        )

    def _record_payment(self, amount, idempotency_key, **extra_data):
        client = APIClient()
        client.force_authenticate(self.owner)
        return client.post(
            reverse('sales:customer-record-payment', kwargs={'pk': self.customer.pk}),
            {'amount': str(amount), 'payment_method': 'CASH', **extra_data},
            format='json',
            HTTP_IDEMPOTENCY_KEY=idempotency_key,
        )

    def test_customer_credit_balance_uses_completed_sales_only(self):
        Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=self.customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            subtotal=Decimal('120.00'),
            discount=Decimal('0.00'),
            tax=Decimal('0.00'),
            total=Decimal('120.00'),
            payment_status='PARTIAL',
            amount_paid=Decimal('40.00'),
            sold_by=self.owner,
        )
        Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=self.customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            subtotal=Decimal('90.00'),
            discount=Decimal('0.00'),
            tax=Decimal('0.00'),
            total=Decimal('90.00'),
            payment_status='PENDING',
            amount_paid=Decimal('0.00'),
            sold_by=self.owner,
        )

        self.assertEqual(self.customer.total_sales, Decimal('210.00'))
        self.assertEqual(self.customer.total_paid, Decimal('40.00'))
        self.assertEqual(self.customer.outstanding_balance, Decimal('170.00'))

    def test_first_payment_preserves_legacy_debt_before_recording_payment(self):
        historical_sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=self.customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            total=Decimal('200.00'),
            amount_paid=Decimal('50.00'),
            payment_method='DEBT',
            payment_status='PARTIAL',
            sold_by=self.owner,
        )
        client = APIClient()
        client.force_authenticate(self.owner)

        response = client.post(
            reverse(
                'sales:customer-record-payment',
                kwargs={'pk': self.customer.pk},
            ),
            {'amount': '40.00', 'payment_method': 'CASH'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='00000000-0000-4000-8000-000000000001',
        )

        historical_sale.refresh_from_db()
        opening = self.customer.ledger_entries.get(entry_type='OPENING_BALANCE')
        payment_entry = self.customer.ledger_entries.get(entry_type='PAYMENT')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(opening.amount, Decimal('150.00'))
        self.assertEqual(opening.balance_after, Decimal('150.00'))
        self.assertEqual(payment_entry.amount, Decimal('40.00'))
        self.assertEqual(payment_entry.balance_after, Decimal('110.00'))
        self.assertEqual(self.customer.outstanding_balance, Decimal('110.00'))
        self.assertEqual(historical_sale.total, Decimal('200.00'))
        self.assertEqual(historical_sale.amount_paid, Decimal('50.00'))
        self.assertEqual(historical_sale.status, 'COMPLETED')

    def test_partial_debt_repayment_records_payment_and_preserves_original_sale(self):
        sale = self._create_credit_sale()
        key = '00000000-0000-4000-8000-000000000002'

        response = self._record_payment(
            '2000.00',
            key,
            reference='CASH-REF-1',
            notes='Part payment',
        )

        sale.refresh_from_db()
        payment = CustomerPayment.objects.get(idempotency_key=key)
        ledger_entry = CustomerLedgerEntry.objects.get(payment=payment)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['new_balance'], Decimal('3000.00'))
        self.assertEqual(response.data['payment']['transaction_type'], 'DEBT_REPAYMENT')
        self.assertEqual(response.data['payment']['transaction_type_display'], 'Debt Repayment')
        self.assertEqual(payment.amount, Decimal('2000.00'))
        self.assertEqual(payment.customer_id, self.customer.id)
        self.assertEqual(payment.pharmacy_id, self.pharmacy.id)
        self.assertEqual(payment.payment_method, 'CASH')
        self.assertEqual(payment.reference, 'CASH-REF-1')
        self.assertIsNotNone(payment.created_at)
        self.assertEqual(ledger_entry.entry_type, 'PAYMENT')
        self.assertEqual(ledger_entry.description, 'Debt Repayment')
        self.assertEqual(ledger_entry.balance_after, Decimal('3000.00'))
        self.assertEqual(self.customer.outstanding_balance, Decimal('3000.00'))
        self.assertEqual(self.customer.total_paid, Decimal('2000.00'))
        self.assertEqual(sale.total, Decimal('5000.00'))
        self.assertEqual(sale.amount_paid, Decimal('0.00'))
        self.assertEqual(sale.payment_status, 'PENDING')
        self.assertEqual(sale.status, 'COMPLETED')

        history_response = APIClient()
        history_response.force_authenticate(self.owner)
        history_response = history_response.get(
            reverse('sales:customer-payments', kwargs={'pk': self.customer.pk})
        )
        self.assertEqual(history_response.status_code, 200)
        self.assertEqual(history_response.data[0]['transaction_type_display'], 'Debt Repayment')

    def test_full_debt_repayment_clears_balance_without_changing_sale(self):
        sale = self._create_credit_sale()

        response = self._record_payment(
            '5000.00',
            '00000000-0000-4000-8000-000000000003',
        )

        sale.refresh_from_db()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['new_balance'], Decimal('0.00'))
        self.assertEqual(self.customer.outstanding_balance, Decimal('0.00'))
        self.assertEqual(sale.amount_paid, Decimal('0.00'))
        self.assertEqual(sale.payment_status, 'PENDING')
        self.assertEqual(sale.total, Decimal('5000.00'))

    def test_repeated_payment_request_is_idempotent_and_conflicting_reuse_is_rejected(self):
        self._create_credit_sale()
        key = '00000000-0000-4000-8000-000000000004'

        first = self._record_payment('2000.00', key)
        repeated = self._record_payment('2000.00', key)
        conflicting = self._record_payment('1000.00', key)

        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(repeated.status_code, 201, repeated.data)
        self.assertEqual(repeated.data['payment']['id'], first.data['payment']['id'])
        self.assertEqual(conflicting.status_code, 409)
        self.assertEqual(CustomerPayment.objects.count(), 1)
        self.assertEqual(
            CustomerLedgerEntry.objects.filter(entry_type='PAYMENT').count(),
            1,
        )
        self.assertEqual(self.customer.outstanding_balance, Decimal('3000.00'))

    def test_invalid_and_overpayment_amounts_are_rejected(self):
        self._create_credit_sale()

        for index, amount in enumerate(('0.00', '-1.00', '5000.01'), start=5):
            with self.subTest(amount=amount):
                response = self._record_payment(
                    amount,
                    f'00000000-0000-4000-8000-{index:012d}',
                )
                self.assertEqual(response.status_code, 400, response.data)

        self.assertEqual(CustomerPayment.objects.count(), 0)
        self.assertEqual(self.customer.outstanding_balance, Decimal('5000.00'))

    def test_unauthenticated_user_cannot_record_customer_payment(self):
        self._create_credit_sale()
        client = APIClient()

        response = client.post(
            reverse('sales:customer-record-payment', kwargs={'pk': self.customer.pk}),
            {
                'amount': '2000.00',
                'payment_method': 'CASH',
            },
            format='json',
            HTTP_IDEMPOTENCY_KEY='00000000-0000-4000-8000-000000000011',
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(CustomerPayment.objects.count(), 0)
        self.assertEqual(self.customer.outstanding_balance, Decimal('5000.00'))

    def test_staff_cannot_record_payment_for_another_pharmacy_customer(self):
        other_owner = User.objects.create_user(
            email='other-credit-owner@test.com',
            password='testpass123',
            role='PHARMACY_OWNER',
        )
        other_pharmacy = PharmacyBrand.objects.create(
            owner=other_owner,
            legal_name='Other Credit Pharmacy',
            brand_name='Other Credit Pharmacy',
            verification_status='VERIFIED',
        )
        staff = User.objects.create_user(
            email='other-pharmacy-staff@test.com',
            password='testpass123',
            role='PHARMACY_STAFF',
        )
        PharmacyMembership.objects.create(
            user=staff,
            pharmacy=other_pharmacy,
            role='PHARMACY_STAFF',
            status='APPROVED',
        )
        self._create_credit_sale()

        client = APIClient()
        client.force_authenticate(staff)
        response = client.post(
            reverse('sales:customer-record-payment', kwargs={'pk': self.customer.pk}),
            {'amount': '2000.00', 'payment_method': 'CASH'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='00000000-0000-4000-8000-000000000010',
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(CustomerPayment.objects.count(), 0)

    def test_customer_payment_application_updates_sale_and_respects_remaining_balance(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=self.customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            subtotal=Decimal('100.00'),
            discount=Decimal('0.00'),
            tax=Decimal('0.00'),
            total=Decimal('100.00'),
            payment_status='PARTIAL',
            amount_paid=Decimal('25.00'),
            sold_by=self.owner,
        )

        sale.apply_customer_payment(Decimal('20.00'))
        sale.refresh_from_db()

        self.assertEqual(sale.amount_paid, Decimal('45.00'))
        self.assertEqual(sale.payment_status, 'PARTIAL')

        with self.assertRaises(ValueError):
            sale.apply_customer_payment(Decimal('200.00'))

    def test_anonymous_credit_sale_is_rejected(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=None,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='DRAFT',
            subtotal=Decimal('100.00'),
            discount=Decimal('0.00'),
            tax=Decimal('0.00'),
            total=Decimal('100.00'),
            amount_paid=Decimal('0.00'),
            payment_status='PENDING',
            created_by=self.owner,
        )

        with self.assertRaises(ValueError):
            sale.validate_customer_payment_request(Decimal('50.00'))

    def test_customer_payment_later_sets_sale_to_credit_status(self):
        sale = Sale.objects.create(
            pharmacy=self.pharmacy,
            customer=self.customer,
            receipt_number=generate_receipt_number(self.pharmacy.id),
            status='COMPLETED',
            subtotal=Decimal('100.00'),
            discount=Decimal('0.00'),
            tax=Decimal('0.00'),
            total=Decimal('100.00'),
            payment_status='PENDING',
            amount_paid=Decimal('0.00'),
            sold_by=self.owner,
        )

        sale.apply_customer_payment(Decimal('20.00'))
        sale.refresh_from_db()

        self.assertEqual(sale.amount_paid, Decimal('20.00'))
        self.assertEqual(sale.payment_status, 'PARTIAL')
        self.assertEqual(sale.remaining_balance, Decimal('80.00'))
