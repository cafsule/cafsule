from decimal import Decimal
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from inventory.models import (
    InventoryBatch,
    PharmacyInventoryItem,
    PharmacyInventoryUnitConfiguration,
    PharmacyPackagingGTINMapping,
    PharmacyPackagingPrice,
)
from medicine.models import (
    Medicine,
    MedicinePackaging,
    MedicinePackagingGTINSubmission,
)
from pharmacy.models import PharmacyBrand
from pharmacy.models import PharmacyMembership


User = get_user_model()


class PharmacyInventoryUnitConfigurationTests(TestCase):
    @staticmethod
    def make_gtin(body):
        weighted_sum = sum(
            int(digit) * (3 if index % 2 == 0 else 1)
            for index, digit in enumerate(reversed(body))
        )
        return f'{body}{(10 - weighted_sum % 10) % 10}'

    def setUp(self):
        self.owner_a = User.objects.create_user(
            email='units-owner-a@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.owner_b = User.objects.create_user(
            email='units-owner-b@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.pharmacy_a = PharmacyBrand.objects.create(
            owner=self.owner_a,
            legal_name='Units Pharmacy A',
            brand_name='Units Pharmacy A',
        )
        self.pharmacy_b = PharmacyBrand.objects.create(
            owner=self.owner_b,
            legal_name='Units Pharmacy B',
            brand_name='Units Pharmacy B',
        )
        self.medicine = Medicine.objects.create(
            generic_name='Unit Configuration Medicine',
            strength='500mg',
            dosage_form='TABLET',
        )
        self.other_medicine = Medicine.objects.create(
            generic_name='Other Unit Configuration Medicine',
            strength='10mg/ml',
            dosage_form='SYRUP',
        )
        self.inventory_a = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy_a,
            medicine=self.medicine,
            selling_price=Decimal('100.00'),
        )
        self.inventory_b = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy_b,
            medicine=self.medicine,
            selling_price=Decimal('110.00'),
        )
        self.gtins = [
            MedicinePackaging.objects.create(
                medicine=self.medicine,
                gtin=self.make_gtin(body),
                packaging_level='PACK',
                conversion_factor=10,
            )
            for body in ('0601234567890', '0601234567891')
        ]
        self.client = APIClient()

    def test_pharmacies_configure_same_medicine_independently(self):
        config_a = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        config_b = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_b,
            base_unit_name='Box',
            sub_unit_name='Bottle',
            sub_units_per_base=24,
        )

        self.assertNotEqual(config_a.pk, config_b.pk)
        self.assertEqual(config_a.sub_units_per_base, 10)
        self.assertEqual(config_b.sub_units_per_base, 24)

    def test_base_only_configuration_needs_no_conversion(self):
        config = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Bottle',
        )

        self.assertEqual(config.sub_unit_name, '')
        self.assertIsNone(config.sub_units_per_base)

    def test_subunit_configuration_requires_positive_conversion(self):
        for conversion in (None, 0):
            with self.subTest(conversion=conversion):
                with self.assertRaises(ValidationError):
                    PharmacyInventoryUnitConfiguration.objects.create(
                        inventory_item=self.inventory_a,
                        base_unit_name='Carton',
                        sub_unit_name='Bottle',
                        sub_units_per_base=conversion,
                    )

    def test_base_name_cannot_be_blank_and_conversion_cannot_be_orphaned(self):
        for values in (
            {'base_unit_name': '   '},
            {'base_unit_name': 'Bottle', 'sub_units_per_base': 24},
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValidationError):
                    PharmacyInventoryUnitConfiguration.objects.create(
                        inventory_item=self.inventory_a,
                        **values,
                    )

    def test_duplicate_configuration_is_prevented_by_database(self):
        PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PharmacyInventoryUnitConfiguration.objects.bulk_create([
                    PharmacyInventoryUnitConfiguration(
                        inventory_item=self.inventory_a,
                        base_unit_name='Box',
                    )
                ])

    def test_bulk_writes_cannot_bypass_nonblank_unit_name_constraints(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PharmacyInventoryUnitConfiguration.objects.bulk_create([
                    PharmacyInventoryUnitConfiguration(
                        inventory_item=self.inventory_a,
                        base_unit_name='   ',
                    )
                ])

    def test_unit_configuration_api_is_scoped_to_owning_pharmacy(self):
        config = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_b,
            base_unit_name='Bottle',
        )
        self.client.force_authenticate(user=self.owner_a)
        detail_url = f'/api/inventory/unit-configurations/{config.pk}/'

        self.assertEqual(self.client.get(detail_url).status_code, 404)
        self.assertEqual(
            self.client.patch(detail_url, {'base_unit_name': 'Tube'}).status_code,
            404,
        )
        response = self.client.post(
            '/api/inventory/unit-configurations/',
            {'inventory_item_id': str(self.inventory_b.pk), 'base_unit_name': 'Tube'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_unit_configuration_api_creates_base_and_subunit(self):
        self.client.force_authenticate(user=self.owner_a)
        response = self.client.post(
            '/api/inventory/unit-configurations/',
            {
                'inventory_item_id': str(self.inventory_a.pk),
                'base_unit_name': 'Pack',
                'sub_unit_name': 'Strip',
                'sub_units_per_base': 10,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['sub_units_per_base'], 10)

    def test_unit_configuration_list_and_detail_endpoints(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        self.client.force_authenticate(user=self.owner_a)

        list_response = self.client.get('/api/inventory/unit-configurations/')
        detail_response = self.client.get(
            f'/api/inventory/unit-configurations/{configuration.pk}/'
        )

        self.assertEqual(list_response.status_code, 200, list_response.data)
        self.assertEqual(len(list_response.data), 1)
        self.assertEqual(list_response.data[0]['id'], str(configuration.pk))
        self.assertEqual(detail_response.status_code, 200, detail_response.data)
        self.assertEqual(detail_response.data['base_unit_name'], 'Pack')

    def test_global_gtin_maps_to_pharmacy_unit_role_without_changing_shared_record(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        original_factor = self.gtins[0].conversion_factor
        mapping = PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        self.gtins[0].refresh_from_db()

        self.assertEqual(mapping.packaging.gtin, self.gtins[0].gtin)
        self.assertEqual(self.gtins[0].conversion_factor, original_factor)

    def test_pharmacy_context_lookup_returns_base_unit(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[0].gtin},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['medicine']['id'], str(self.medicine.pk))
        self.assertEqual(response.data['gtin'], self.gtins[0].gtin)
        self.assertEqual(response.data['unit_role'], 'BASE')
        self.assertEqual(response.data['base_unit_name'], 'Pack')
        self.assertEqual(response.data['sub_unit_name'], 'Strip')
        self.assertEqual(response.data['sub_units_per_base'], 10)
        self.assertNotIn('conversion_factor', response.data['packaging'])

    def test_lookup_returns_pharmacy_inventory_stock_and_active_role_prices(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            unit_role='BASE',
            selling_price=Decimal('900.00'),
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            unit_role='SUB_UNIT',
            selling_price=Decimal('100.00'),
            is_active=False,
        )
        InventoryBatch.objects.create(
            inventory_item=self.inventory_a,
            batch_number='GTIN-LOOKUP-STOCK',
            quantity=23,
            expiry_date=timezone.localdate() + timedelta(days=30),
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[0].gtin},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['inventory_item']['id'], str(self.inventory_a.pk))
        self.assertEqual(response.data['inventory_item']['total_quantity'], 23)
        self.assertEqual(response.data['inventory_item']['selling_price'], '100.00')
        self.assertEqual(response.data['selling_prices'], {
            'BASE': '900.00',
            'SUB_UNIT': None,
        })

    def test_unconfigured_inventory_uses_shared_gtin_as_simple_stock_identity(self):
        InventoryBatch.objects.create(
            inventory_item=self.inventory_a,
            batch_number='SIMPLE-GTIN-LOT',
            quantity=23,
            expiry_date=timezone.localdate() + timedelta(days=30),
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[0].gtin},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['source'], 'SHARED')
        self.assertEqual(response.data['medicine']['id'], str(self.medicine.pk))
        self.assertEqual(response.data['gtin'], self.gtins[0].gtin)
        self.assertEqual(response.data['inventory_item']['id'], str(self.inventory_a.pk))
        self.assertEqual(response.data['inventory_item']['selling_price'], '100.00')
        self.assertEqual(response.data['inventory_item']['total_quantity'], 23)
        self.assertIsNone(response.data['base_unit_name'])
        self.assertEqual(response.data['unit_role'], '')
        self.assertEqual(response.data['selling_prices'], {
            'BASE': None,
            'SUB_UNIT': None,
        })

    def test_unconfigured_private_gtin_returns_pharmacy_inventory_price_and_stock_only_locally(self):
        private_gtin = self.make_gtin('98765432109')
        MedicinePackagingGTINSubmission.objects.create(
            medicine=self.medicine,
            gtin=private_gtin,
            pharmacy=self.pharmacy_a,
        )
        InventoryBatch.objects.create(
            inventory_item=self.inventory_a,
            batch_number='PRIVATE-SIMPLE-GTIN-LOT',
            quantity=12,
            expiry_date=timezone.localdate() + timedelta(days=30),
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': private_gtin},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['source'], 'PRIVATE')
        self.assertEqual(response.data['medicine']['id'], str(self.medicine.pk))
        self.assertEqual(response.data['inventory_item']['id'], str(self.inventory_a.pk))
        self.assertEqual(response.data['inventory_item']['selling_price'], '100.00')
        self.assertEqual(response.data['inventory_item']['total_quantity'], 12)
        self.assertIsNone(response.data['base_unit_name'])
        self.assertEqual(response.data['unit_role'], '')

        self.client.force_authenticate(user=self.owner_b)
        isolated = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': private_gtin},
        )
        self.assertEqual(isolated.status_code, 404)

    def test_pharmacy_context_lookup_returns_subunit_and_local_conversion(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[1],
            unit_role='SUB_UNIT',
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[1].gtin},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['unit_role'], 'SUB_UNIT')
        self.assertEqual(response.data['sub_units_per_base'], 10)

    def test_same_gtin_resolves_differently_for_two_pharmacies(self):
        config_a = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        config_b = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_b,
            base_unit_name='Box',
            sub_unit_name='Bottle',
            sub_units_per_base=24,
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=config_a,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=config_b,
            packaging=self.gtins[0],
            unit_role='SUB_UNIT',
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            unit_role='BASE',
            selling_price=Decimal('900.00'),
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_b,
            unit_role='SUB_UNIT',
            selling_price=Decimal('10.00'),
        )

        self.client.force_authenticate(user=self.owner_a)
        response_a = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[0].gtin},
        )
        self.client.force_authenticate(user=self.owner_b)
        response_b = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[0].gtin},
        )

        self.assertEqual(response_a.status_code, 200)
        self.assertEqual(response_b.status_code, 200)
        self.assertEqual(response_a.data['unit_role'], 'BASE')
        self.assertEqual(response_a.data['base_unit_name'], 'Pack')
        self.assertEqual(response_b.data['unit_role'], 'SUB_UNIT')
        self.assertEqual(response_b.data['base_unit_name'], 'Box')
        self.assertEqual(response_a.data['selling_prices'], {
            'BASE': '900.00',
            'SUB_UNIT': None,
        })
        self.assertEqual(response_b.data['selling_prices'], {
            'BASE': None,
            'SUB_UNIT': '10.00',
        })

    def test_lookup_rejects_another_pharmacy_context(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_b,
            base_unit_name='Bottle',
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {
                'gtin': self.gtins[0].gtin,
                'pharmacy_id': str(self.pharmacy_b.pk),
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_lookup_rejects_invalid_pharmacy_identifier(self):
        self.client.force_authenticate(user=self.owner_a)
        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[0].gtin, 'pharmacy_id': 'not-a-uuid'},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('pharmacy_id', response.data)

    def test_lookup_rejects_gtin_deactivated_after_mapping(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Bottle',
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        self.gtins[0].is_active = False
        self.gtins[0].save()
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[0].gtin},
        )

        self.assertEqual(response.status_code, 404)

    def test_staff_with_multiple_pharmacies_must_select_context(self):
        staff = User.objects.create_user(
            email='units-multi-pharmacy-staff@example.com',
            password='testpass123!',
            role='PHARMACIST',
        )
        for pharmacy in (self.pharmacy_a, self.pharmacy_b):
            PharmacyMembership.objects.create(
                user=staff,
                pharmacy=pharmacy,
                role='PHARMACIST',
                status='APPROVED',
            )
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        self.client.force_authenticate(user=staff)

        response = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': self.gtins[0].gtin},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('pharmacy_id', response.data)

    def test_mapping_rejects_packaging_for_another_medicine(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Bottle',
        )
        other_packaging = MedicinePackaging.objects.create(
            medicine=self.other_medicine,
            gtin=self.make_gtin('0601234567892'),
            packaging_level='BOTTLE',
            conversion_factor=1,
        )

        with self.assertRaises(ValidationError):
            PharmacyPackagingGTINMapping.objects.create(
                configuration=configuration,
                packaging=other_packaging,
                unit_role='BASE',
            )

    def test_mapping_rejects_inactive_gtin_and_gtinless_packaging(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Bottle',
        )
        inactive_packaging = MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=self.make_gtin('0601234567892'),
            packaging_level='BOTTLE',
            conversion_factor=1,
            is_active=False,
        )
        gtinless_packaging = MedicinePackaging.objects.create(
            medicine=self.medicine,
            packaging_level='BOTTLE',
            conversion_factor=1,
        )

        for packaging in (inactive_packaging, gtinless_packaging):
            with self.subTest(packaging=packaging.pk):
                with self.assertRaises(ValidationError):
                    PharmacyPackagingGTINMapping.objects.create(
                        configuration=configuration,
                        packaging=packaging,
                        unit_role='BASE',
                    )

    def test_mapping_serializer_enforces_inactive_gtin_rule(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Bottle',
        )
        inactive_packaging = MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=self.make_gtin('0601234567892'),
            packaging_level='BOTTLE',
            conversion_factor=1,
            is_active=False,
        )
        self.client.force_authenticate(user=self.owner_a)
        response = self.client.post(
            '/api/inventory/packaging-gtin-mappings/',
            {
                'configuration_id': str(configuration.pk),
                'packaging_id': str(inactive_packaging.pk),
                'unit_role': 'BASE',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('packaging', response.data)

    def test_mapping_serializer_rejects_packaging_without_gtin(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Bottle',
        )
        gtinless_packaging = MedicinePackaging.objects.create(
            medicine=self.medicine,
            packaging_level='BOTTLE',
            conversion_factor=1,
        )
        self.client.force_authenticate(user=self.owner_a)
        response = self.client.post(
            '/api/inventory/packaging-gtin-mappings/',
            {
                'configuration_id': str(configuration.pk),
                'packaging_id': str(gtinless_packaging.pk),
                'unit_role': 'BASE',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('packaging', response.data)

    def test_mapping_serializer_rejects_packaging_for_another_medicine(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Bottle',
        )
        other_packaging = MedicinePackaging.objects.create(
            medicine=self.other_medicine,
            gtin=self.make_gtin('0601234567892'),
            packaging_level='BOTTLE',
            conversion_factor=1,
        )
        self.client.force_authenticate(user=self.owner_a)
        response = self.client.post(
            '/api/inventory/packaging-gtin-mappings/',
            {
                'configuration_id': str(configuration.pk),
                'packaging_id': str(other_packaging.pk),
                'unit_role': 'BASE',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('packaging', response.data)

    def test_duplicate_mapping_is_rejected(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
        )
        PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='BASE',
        )

        with self.assertRaises(ValidationError):
            PharmacyPackagingGTINMapping.objects.create(
                configuration=configuration,
                packaging=self.gtins[0],
                unit_role='BASE',
            )

    def test_duplicate_local_role_price_is_rejected(self):
        PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            unit_role='BASE',
            selling_price=Decimal('100.00'),
        )

        with self.assertRaises(ValidationError):
            PharmacyPackagingPrice.objects.create(
                inventory_item=self.inventory_a,
                unit_role='BASE',
                selling_price=Decimal('110.00'),
            )

    def test_conflicting_legacy_and_local_prices_are_rejected_when_mapped(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            unit_role='BASE',
            selling_price=Decimal('100.00'),
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            packaging=self.gtins[0],
            selling_price=Decimal('110.00'),
        )

        with self.assertRaises(ValidationError):
            PharmacyPackagingGTINMapping.objects.create(
                configuration=configuration,
                packaging=self.gtins[0],
                unit_role='BASE',
            )

    def test_removing_subunit_with_active_mapping_is_rejected_without_partial_update(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        mapping = PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='SUB_UNIT',
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.patch(
            f'/api/inventory/unit-configurations/{configuration.pk}/',
            {'sub_unit_name': '', 'sub_units_per_base': None},
            format='json',
        )

        configuration.refresh_from_db()
        mapping.refresh_from_db()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(configuration.sub_unit_name, 'Strip')
        self.assertEqual(configuration.sub_units_per_base, 10)
        self.assertTrue(mapping.is_active)

    def test_removing_subunit_with_active_price_is_rejected(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        price = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            unit_role='SUB_UNIT',
            selling_price=Decimal('5.00'),
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.patch(
            f'/api/inventory/unit-configurations/{configuration.pk}/',
            {'sub_unit_name': '', 'sub_units_per_base': None},
            format='json',
        )

        configuration.refresh_from_db()
        price.refresh_from_db()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(configuration.sub_unit_name, 'Strip')
        self.assertEqual(price.unit_role, 'SUB_UNIT')

    def test_safe_configuration_update_preserves_related_records(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        mapping = PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        self.client.force_authenticate(user=self.owner_a)

        response = self.client.patch(
            f'/api/inventory/unit-configurations/{configuration.pk}/',
            {'base_unit_name': 'Carton'},
            format='json',
        )

        mapping.refresh_from_db()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['base_unit_name'], 'Carton')
        self.assertEqual(mapping.packaging_id, self.gtins[0].pk)
        self.assertEqual(mapping.unit_role, 'BASE')

    def test_mapping_api_is_pharmacy_scoped_and_rejects_missing_subunit(self):
        config_a = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Bottle',
        )
        config_b = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_b,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        mapping_b = PharmacyPackagingGTINMapping.objects.create(
            configuration=config_b,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        self.client.force_authenticate(user=self.owner_a)
        self.assertEqual(
            self.client.get(
                f'/api/inventory/packaging-gtin-mappings/{mapping_b.pk}/'
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.patch(
                f'/api/inventory/packaging-gtin-mappings/{mapping_b.pk}/',
                {'unit_role': 'BASE'},
                format='json',
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(
                f'/api/inventory/packaging-gtin-mappings/{mapping_b.pk}/'
            ).status_code,
            404,
        )
        response = self.client.post(
            '/api/inventory/packaging-gtin-mappings/',
            {
                'configuration_id': str(config_a.pk),
                'packaging_id': str(self.gtins[0].pk),
                'unit_role': 'SUB_UNIT',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_gtin_mapping_list_and_detail_endpoints_are_pharmacy_scoped(self):
        config_a = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
        )
        config_b = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_b,
            base_unit_name='Box',
        )
        mapping_a = PharmacyPackagingGTINMapping.objects.create(
            configuration=config_a,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        mapping_b = PharmacyPackagingGTINMapping.objects.create(
            configuration=config_b,
            packaging=self.gtins[1],
            unit_role='BASE',
        )
        self.client.force_authenticate(user=self.owner_a)

        list_response = self.client.get('/api/inventory/packaging-gtin-mappings/')
        detail_response = self.client.get(
            f'/api/inventory/packaging-gtin-mappings/{mapping_a.pk}/'
        )
        other_pharmacy_detail = self.client.get(
            f'/api/inventory/packaging-gtin-mappings/{mapping_b.pk}/'
        )

        self.assertEqual(list_response.status_code, 200, list_response.data)
        self.assertEqual(len(list_response.data), 1)
        self.assertEqual(list_response.data[0]['id'], str(mapping_a.pk))
        self.assertEqual(detail_response.status_code, 200, detail_response.data)
        self.assertEqual(
            detail_response.data['packaging_gtin'],
            self.gtins[0].gtin,
        )
        self.assertEqual(other_pharmacy_detail.status_code, 404)

    def test_mapping_list_exposes_exact_configuration_for_same_gtin_and_role(self):
        configuration_a = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        configuration_b = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_b,
            base_unit_name='Box',
            sub_unit_name='Bottle',
            sub_units_per_base=24,
        )
        mapping_a = PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration_a,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        mapping_b = PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration_b,
            packaging=self.gtins[0],
            unit_role='BASE',
        )
        staff = User.objects.create_user(
            email='units-shared-mapping-staff@example.com',
            password='testpass123!',
            role='PHARMACIST',
        )
        for pharmacy in (self.pharmacy_a, self.pharmacy_b):
            PharmacyMembership.objects.create(
                user=staff,
                pharmacy=pharmacy,
                role='PHARMACIST',
                status='APPROVED',
            )
        self.client.force_authenticate(user=staff)

        response = self.client.get('/api/inventory/packaging-gtin-mappings/')

        self.assertEqual(response.status_code, 200, response.data)
        results = (
            response.data.get('results', response.data)
            if isinstance(response.data, dict)
            else response.data
        )
        mappings_by_configuration = {
            entry['unit_configuration']: entry
            for entry in results
            if entry['packaging_gtin'] == self.gtins[0].gtin
        }
        self.assertEqual(
            set(mappings_by_configuration),
            {str(configuration_a.pk), str(configuration_b.pk)},
        )
        self.assertEqual(mappings_by_configuration[str(configuration_a.pk)]['id'], str(mapping_a.pk))
        self.assertEqual(mappings_by_configuration[str(configuration_b.pk)]['id'], str(mapping_b.pk))
        self.assertEqual(mappings_by_configuration[str(configuration_a.pk)]['unit_role'], 'BASE')
        self.assertEqual(mappings_by_configuration[str(configuration_b.pk)]['unit_role'], 'BASE')

        update_response = self.client.patch(
            f'/api/inventory/packaging-gtin-mappings/{mappings_by_configuration[str(configuration_a.pk)]["id"]}/',
            {'unit_role': 'SUB_UNIT'},
            format='json',
        )
        self.assertEqual(update_response.status_code, 200, update_response.data)
        self.assertEqual(
            update_response.data['unit_configuration'],
            str(configuration_a.pk),
        )
        self.assertEqual(update_response.data['unit_role'], 'SUB_UNIT')
        mapping_a.refresh_from_db()
        mapping_b.refresh_from_db()
        self.assertEqual(mapping_a.unit_role, 'SUB_UNIT')
        self.assertTrue(mapping_b.is_active)
        self.assertEqual(mapping_b.unit_role, 'BASE')

        delete_response = self.client.delete(
            f'/api/inventory/packaging-gtin-mappings/{mappings_by_configuration[str(configuration_a.pk)]["id"]}/'
        )
        self.assertEqual(delete_response.status_code, 204)
        self.assertFalse(
            PharmacyPackagingGTINMapping.objects.filter(pk=mapping_a.pk).exists()
        )
        self.assertTrue(
            PharmacyPackagingGTINMapping.objects.filter(pk=mapping_b.pk).exists()
        )

    def test_legacy_and_local_unit_prices_coexist_and_stock_is_unchanged(self):
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=self.inventory_a,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        batch = InventoryBatch.objects.create(
            inventory_item=self.inventory_a,
            batch_number='UNIT-TEST-1',
            quantity=50,
            expiry_date='2035-01-01',
            cost_per_unit=Decimal('10.00'),
        )
        legacy_price = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            packaging=self.gtins[0],
            selling_price=Decimal('500.00'),
        )
        local_price = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            unit_role='SUB_UNIT',
            selling_price=Decimal('55.00'),
        )
        batch.refresh_from_db()
        legacy_price.refresh_from_db()

        self.assertEqual(batch.quantity, 50)
        self.assertEqual(legacy_price.packaging_id, self.gtins[0].pk)
        self.assertEqual(local_price.unit_role, 'SUB_UNIT')
        self.assertEqual(configuration.inventory_item_id, self.inventory_a.pk)
