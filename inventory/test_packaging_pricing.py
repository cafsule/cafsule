from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from inventory.models import PharmacyInventoryItem, PharmacyPackagingPrice
from medicine.models import Medicine, MedicinePackaging
from pharmacy.models import PharmacyBrand


User = get_user_model()


class PharmacyPackagingPriceModelTests(TestCase):
    @staticmethod
    def make_gtin(body):
        weighted_sum = sum(
            int(digit) * (3 if index % 2 == 0 else 1)
            for index, digit in enumerate(reversed(body))
        )
        return f'{body}{(10 - weighted_sum % 10) % 10}'

    def setUp(self):
        self.owner_a = User.objects.create_user(
            email='pricing-owner-a@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.owner_b = User.objects.create_user(
            email='pricing-owner-b@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.pharmacy_a = PharmacyBrand.objects.create(
            owner=self.owner_a,
            legal_name='Pricing Pharmacy A',
            brand_name='Pricing Pharmacy A',
        )
        self.pharmacy_b = PharmacyBrand.objects.create(
            owner=self.owner_b,
            legal_name='Pricing Pharmacy B',
            brand_name='Pricing Pharmacy B',
        )
        self.medicine = Medicine.objects.create(
            generic_name='Pricing Test Medicine',
            strength='500mg',
            dosage_form='TABLET',
        )
        self.other_medicine = Medicine.objects.create(
            generic_name='Other Pricing Test Medicine',
            strength='250mg',
            dosage_form='TABLET',
        )
        self.packaging_pack = self.create_packaging('0601234567890', 'PACK', 8)
        self.packaging_strip = self.create_packaging('0601234567891', 'STRIP', 1)
        self.other_packaging = self.create_packaging(
            '0601234567892',
            'PACK',
            12,
            medicine=self.other_medicine,
        )
        self.inventory_a = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy_a,
            medicine=self.medicine,
            selling_price=Decimal('99.00'),
        )
        self.inventory_b = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy_b,
            medicine=self.medicine,
            selling_price=Decimal('88.00'),
        )

    def create_packaging(self, gtin_body, level, factor, medicine=None):
        return MedicinePackaging.objects.create(
            medicine=medicine or self.medicine,
            gtin=self.make_gtin(gtin_body),
            packaging_level=level,
            conversion_factor=factor,
        )

    def test_pharmacy_can_have_pack_and_strip_prices(self):
        pack_price = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            packaging=self.packaging_pack,
            selling_price=Decimal('4000.00'),
        )
        strip_price = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            packaging=self.packaging_strip,
            selling_price=Decimal('500.00'),
        )

        self.assertEqual(self.inventory_a.packaging_prices.count(), 2)
        self.assertEqual(pack_price.selling_price, Decimal('4000.00'))
        self.assertEqual(strip_price.selling_price, Decimal('500.00'))

    def test_pharmacies_can_set_different_prices_for_same_medicine(self):
        price_a = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            packaging=self.packaging_pack,
            selling_price=Decimal('4000.00'),
        )
        price_b = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_b,
            packaging=self.packaging_pack,
            selling_price=Decimal('4500.00'),
        )

        self.assertEqual(price_a.selling_price, Decimal('4000.00'))
        self.assertEqual(price_b.selling_price, Decimal('4500.00'))

    def test_updating_one_pharmacy_price_does_not_change_another(self):
        price_a = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            packaging=self.packaging_pack,
            selling_price=Decimal('4000.00'),
        )
        price_b = PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_b,
            packaging=self.packaging_pack,
            selling_price=Decimal('4500.00'),
        )

        price_a.selling_price = Decimal('4100.00')
        price_a.save()
        price_b.refresh_from_db()

        self.assertEqual(price_a.selling_price, Decimal('4100.00'))
        self.assertEqual(price_b.selling_price, Decimal('4500.00'))

    def test_duplicate_inventory_item_and_packaging_price_is_rejected(self):
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            packaging=self.packaging_pack,
            selling_price=Decimal('4000.00'),
        )

        with self.assertRaises(ValidationError):
            PharmacyPackagingPrice.objects.create(
                inventory_item=self.inventory_a,
                packaging=self.packaging_pack,
                selling_price=Decimal('4200.00'),
            )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PharmacyPackagingPrice.objects.bulk_create([
                    PharmacyPackagingPrice(
                        inventory_item=self.inventory_a,
                        packaging=self.packaging_pack,
                        selling_price=Decimal('4200.00'),
                    )
                ])

    def test_packaging_for_another_medicine_is_rejected(self):
        with self.assertRaises(ValidationError):
            PharmacyPackagingPrice.objects.create(
                inventory_item=self.inventory_a,
                packaging=self.other_packaging,
                selling_price=Decimal('4000.00'),
            )

    def test_negative_price_is_rejected(self):
        with self.assertRaises(ValidationError):
            PharmacyPackagingPrice.objects.create(
                inventory_item=self.inventory_a,
                packaging=self.packaging_pack,
                selling_price=Decimal('-0.01'),
            )

    def test_existing_inventory_selling_prices_remain_unchanged(self):
        original_prices = (
            self.inventory_a.selling_price,
            self.inventory_b.selling_price,
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_a,
            packaging=self.packaging_pack,
            selling_price=Decimal('4000.00'),
        )
        PharmacyPackagingPrice.objects.create(
            inventory_item=self.inventory_b,
            packaging=self.packaging_pack,
            selling_price=Decimal('4500.00'),
        )

        self.inventory_a.refresh_from_db()
        self.inventory_b.refresh_from_db()
        self.assertEqual(
            (self.inventory_a.selling_price, self.inventory_b.selling_price),
            original_prices,
        )
