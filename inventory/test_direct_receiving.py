from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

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
from pharmacy.models import PharmacyBrand
from sales.models import StockMovement


User = get_user_model()


class DirectInventoryReceivingTests(TestCase):
    @staticmethod
    def make_gtin(body):
        weighted_sum = sum(
            int(digit) * (3 if index % 2 == 0 else 1)
            for index, digit in enumerate(reversed(body))
        )
        return f'{body}{(10 - weighted_sum % 10) % 10}'

    def setUp(self):
        self.owner = User.objects.create_user(
            email='direct-receive-owner@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.other_owner = User.objects.create_user(
            email='direct-receive-other@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Direct Receive Pharmacy',
            brand_name='Direct Receive Pharmacy',
        )
        self.other_pharmacy = PharmacyBrand.objects.create(
            owner=self.other_owner,
            legal_name='Other Direct Receive Pharmacy',
            brand_name='Other Direct Receive Pharmacy',
        )
        self.medicine = Medicine.objects.create(
            generic_name='Direct Receiving Medicine',
            strength='500mg',
            dosage_form='TABLET',
        )
        self.item = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=self.medicine,
            selling_price=Decimal('100.00'),
            created_by=self.owner,
        )
        self.other_item = PharmacyInventoryItem.objects.create(
            pharmacy=self.other_pharmacy,
            medicine=self.medicine,
            selling_price=Decimal('100.00'),
            created_by=self.other_owner,
        )
        self.configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.item,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        self.packaging = MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=self.make_gtin('12345678901'),
            packaging_level='PACK',
            conversion_factor=1,
        )
        self.mapping = PharmacyPackagingGTINMapping.objects.create(
            configuration=self.configuration,
            packaging=self.packaging,
            unit_role='BASE',
        )
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.expiry = timezone.localdate() + timedelta(days=180)

    def receive(self, **overrides):
        payload = {
            'inventory_item_id': str(self.item.pk),
            'quantity': 1,
            'unit_role': 'BASE',
            'batch_number': 'LOT-001',
            'expiry_date': self.expiry.isoformat(),
            'cost_per_unit': '1000.00',
        }
        payload.update(overrides)
        return self.client.post('/api/inventory/batches/direct-receive/', payload, format='json')

    def test_base_unit_receipt_converts_to_internal_quantity_and_cost(self):
        response = self.receive(quantity=5, gtin=self.packaging.gtin)

        self.assertEqual(response.status_code, 201, response.data)
        batch = InventoryBatch.objects.get(inventory_item=self.item)
        self.assertEqual(batch.quantity, 50)
        self.assertEqual(batch.cost_per_unit, Decimal('100.00'))
        self.assertEqual(batch.expiry_date, self.expiry)
        movement = StockMovement.objects.get(batch=batch)
        self.assertEqual(movement.movement_type, 'RECEIVE')
        self.assertEqual(movement.quantity_change, 50)
        self.assertIsNone(movement.reference_id)

    def test_subunit_receipt_adds_internal_quantity_without_conversion(self):
        response = self.receive(
            quantity=3,
            unit_role='SUB_UNIT',
            batch_number='LOT-STRIP',
            cost_per_unit='30.00',
        )

        self.assertEqual(response.status_code, 201, response.data)
        batch = InventoryBatch.objects.get(batch_number='LOT-STRIP')
        self.assertEqual(batch.quantity, 3)
        self.assertEqual(batch.cost_per_unit, Decimal('30.00'))
        self.assertEqual(StockMovement.objects.get(batch=batch).quantity_change, 3)

    def test_roleless_gtin_receipt_keeps_ordinary_quantity_and_cost(self):
        response = self.receive(
            quantity=5,
            unit_role='',
            gtin=self.packaging.gtin,
            batch_number='SIMPLE-GTIN-LOT',
            cost_per_unit='1000.00',
        )

        self.assertEqual(response.status_code, 201, response.data)
        batch = InventoryBatch.objects.get(batch_number='SIMPLE-GTIN-LOT')
        self.assertEqual(batch.quantity, 5)
        self.assertEqual(batch.cost_per_unit, Decimal('1000.00'))
        self.assertEqual(batch.expiry_date, self.expiry)
        self.assertEqual(
            StockMovement.objects.get(batch=batch).quantity_change,
            5,
        )

    def test_private_gtin_receipt_keeps_ordinary_quantity_and_is_pharmacy_scoped(self):
        private_gtin = self.make_gtin('98765432109')
        MedicinePackagingGTINSubmission.objects.create(
            medicine=self.medicine,
            gtin=private_gtin,
            pharmacy=self.pharmacy,
            submitted_by=self.owner,
        )
        response = self.receive(
            quantity=3,
            unit_role='',
            gtin=private_gtin,
            batch_number='PRIVATE-GTIN-LOT',
            cost_per_unit='12.50',
        )

        self.assertEqual(response.status_code, 201, response.data)
        batch = InventoryBatch.objects.get(batch_number='PRIVATE-GTIN-LOT')
        self.assertEqual(batch.quantity, 3)
        self.assertEqual(batch.cost_per_unit, Decimal('12.50'))

        self.client.force_authenticate(self.other_owner)
        isolated = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': private_gtin, 'pharmacy_id': str(self.other_pharmacy.pk)},
        )
        self.assertEqual(isolated.status_code, 404)

    def test_different_lots_remain_separate_and_same_lot_accumulates(self):
        self.assertEqual(self.receive(quantity=2).status_code, 201)
        self.assertEqual(self.receive(quantity=3).status_code, 201)
        self.assertEqual(
            self.receive(
                quantity=1,
                batch_number='LOT-002',
                expiry_date=(self.expiry + timedelta(days=30)).isoformat(),
            ).status_code,
            201,
        )

        lots = list(InventoryBatch.objects.filter(inventory_item=self.item).order_by('batch_number'))
        self.assertEqual([(lot.batch_number, lot.quantity, lot.expiry_date) for lot in lots], [
            ('LOT-001', 50, self.expiry),
            ('LOT-002', 10, self.expiry + timedelta(days=30)),
        ])
        self.assertEqual(StockMovement.objects.count(), 3)

    def test_direct_receipt_requires_valid_gtin_role_and_pharmacy_scope(self):
        wrong_role = self.receive(gtin=self.packaging.gtin, unit_role='SUB_UNIT')
        self.assertEqual(wrong_role.status_code, 400)
        self.assertIn('detail', wrong_role.data)

        self.client.force_authenticate(self.other_owner)
        unauthorized = self.receive(inventory_item_id=str(self.item.pk))
        self.assertEqual(unauthorized.status_code, 403)
        self.assertFalse(InventoryBatch.objects.filter(inventory_item=self.item).exists())
        self.assertFalse(InventoryBatch.objects.filter(inventory_item=self.other_item).exists())

    def test_direct_receipt_has_no_purchase_order_dependency(self):
        response = self.receive(batch_number='NO-PO-LOT')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(InventoryBatch.objects.filter(inventory_item=self.item).count(), 1)

    def test_inventory_gtins_include_shared_and_only_local_private_submissions(self):
        private_gtin = self.make_gtin('98765432109')
        MedicinePackagingGTINSubmission.objects.create(
            medicine=self.medicine,
            gtin=private_gtin,
            pharmacy=self.pharmacy,
            submitted_by=self.owner,
        )

        own_response = self.client.get('/api/inventory/items/')
        own_data = (
            own_response.data
            if isinstance(own_response.data, list)
            else own_response.data.get('results', [])
        )
        own_item = next(row for row in own_data if row['id'] == str(self.item.pk))
        self.assertEqual(set(own_item['gtins']), {self.packaging.gtin, private_gtin})

        detail_response = self.client.get(
            f'/api/inventory/items/{self.item.pk}/',
        )
        self.assertEqual(detail_response.status_code, 200, detail_response.data)
        self.assertEqual(
            set(detail_response.data['gtins']),
            {self.packaging.gtin, private_gtin},
        )

        self.client.force_authenticate(self.other_owner)
        other_response = self.client.get('/api/inventory/items/')
        other_data = (
            other_response.data
            if isinstance(other_response.data, list)
            else other_response.data.get('results', [])
        )
        other_item = next(row for row in other_data if row['id'] == str(self.other_item.pk))
        self.assertEqual(other_item['gtins'], [self.packaging.gtin])

    def test_role_prices_can_be_created_and_are_pharmacy_scoped(self):
        response = self.client.post(
            '/api/inventory/packaging-prices/',
            {
                'inventory_item_id': str(self.item.pk),
                'unit_role': 'BASE',
                'selling_price': '900.00',
                'is_active': True,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['selling_price'], '900.00')
        self.assertEqual(response.data['inventory_item'], str(self.item.pk))

        self.client.force_authenticate(self.other_owner)
        price_list = self.client.get('/api/inventory/packaging-prices/')
        self.assertEqual(price_list.status_code, 200)
        self.assertEqual(price_list.data, [])

        foreign_create = self.client.post(
            '/api/inventory/packaging-prices/',
            {
                'inventory_item_id': str(self.item.pk),
                'unit_role': 'SUB_UNIT',
                'selling_price': '10.00',
                'is_active': True,
            },
            format='json',
        )
        self.assertEqual(foreign_create.status_code, 400)
