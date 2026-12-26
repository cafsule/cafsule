from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from django.contrib.auth import get_user_model

from medicine.models import Medicine, MedicinePackaging
from pharmacy.models import PharmacyBrand


User = get_user_model()


class MedicinePackagingApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            email='packaging-admin@example.com',
            password='testpass123!',
            role='PLATFORM_ADMIN',
        )
        self.super_admin = User.objects.create_user(
            email='packaging-super-admin@example.com',
            password='testpass123!',
            role='SUPER_ADMIN',
        )
        self.staff = User.objects.create_user(
            email='packaging-staff@example.com',
            password='testpass123!',
            role='PHARMACIST',
        )
        self.owner = User.objects.create_user(
            email='packaging-owner@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.manager = User.objects.create_user(
            email='packaging-manager@example.com',
            password='testpass123!',
            role='PHARMACY_MANAGER',
        )
        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='Packaging API Pharmacy',
            brand_name='Packaging API Pharmacy',
            verification_status='VERIFIED',
        )
        self.medicine = self.create_medicine('Primary')
        self.other_medicine = self.create_medicine('Secondary')

    @staticmethod
    def make_gtin(body):
        weighted_sum = sum(
            int(digit) * (3 if index % 2 == 0 else 1)
            for index, digit in enumerate(reversed(body))
        )
        return f'{body}{(10 - weighted_sum % 10) % 10}'

    def create_medicine(self, suffix):
        return Medicine.objects.create(
            generic_name=f'Packaging API Medicine {suffix}',
            strength='500mg',
            dosage_form='TABLET',
        )

    def create_packaging(self, medicine=None, body='0601234567890', **kwargs):
        return MedicinePackaging.objects.create(
            medicine=medicine or self.medicine,
            gtin=self.make_gtin(body),
            packaging_level='PACK',
            conversion_factor=10,
            **kwargs,
        )

    def set_admin(self):
        self.client.force_authenticate(user=self.admin)

    def test_create_packaging(self):
        self.set_admin()
        gtin = self.make_gtin('0601234567890')

        response = self.client.post('/api/medicine/packaging/', {
            'medicine_id': str(self.medicine.id),
            'gtin': gtin,
            'packaging_level': 'PACK',
            'conversion_factor': 12,
        })

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['medicine']['id'], str(self.medicine.id))
        self.assertEqual(response.data['gtin'], gtin)
        self.assertEqual(response.data['conversion_factor'], 12)

    def test_create_other_packaging_without_gtin(self):
        self.set_admin()

        response = self.client.post('/api/medicine/packaging/', {
            'medicine_id': str(self.medicine.id),
            'packaging_level': 'OTHER',
            'custom_name': 'Dropper bottle',
            'conversion_factor': 1,
        })

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(response.data['gtin'])
        self.assertEqual(response.data['packaging_level'], 'OTHER')
        self.assertEqual(response.data['custom_name'], 'Dropper bottle')
        self.assertEqual(response.data['conversion_factor'], 1)

    def test_create_other_packaging_requires_custom_name(self):
        self.set_admin()

        response = self.client.post('/api/medicine/packaging/', {
            'medicine_id': str(self.medicine.id),
            'packaging_level': 'OTHER',
            'conversion_factor': 1,
        })

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('custom_name', response.data)

    def test_create_rejects_invalid_gtin_when_supplied(self):
        self.set_admin()
        valid_gtin = self.make_gtin('0601234567890')
        invalid_gtin = f'{valid_gtin[:-1]}{(int(valid_gtin[-1]) + 1) % 10}'

        response = self.client.post('/api/medicine/packaging/', {
            'medicine_id': str(self.medicine.id),
            'gtin': invalid_gtin,
            'packaging_level': 'BOTTLE',
            'conversion_factor': 1,
        })

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('gtin', response.data)

    def test_list_and_retrieve_packaging(self):
        packaging = self.create_packaging()
        self.set_admin()

        list_response = self.client.get(
            '/api/medicine/packaging/',
            {'medicine_id': str(self.medicine.id)},
        )
        detail_response = self.client.get(f'/api/medicine/packaging/{packaging.id}/')

        self.assertEqual(list_response.status_code, status.HTTP_200_OK)
        self.assertEqual(list_response.data['count'], 1)
        self.assertEqual(list_response.data['results'][0]['id'], str(packaging.id))
        self.assertEqual(detail_response.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_response.data['medicine']['generic_name'], self.medicine.generic_name)

    def test_update_packaging(self):
        packaging = self.create_packaging()
        self.set_admin()

        response = self.client.patch(
            f'/api/medicine/packaging/{packaging.id}/',
            {'conversion_factor': 24},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['conversion_factor'], 24)

    def test_deactivate_and_reactivate_packaging(self):
        packaging = self.create_packaging()
        self.set_admin()

        deactivate = self.client.post(f'/api/medicine/packaging/{packaging.id}/deactivate/')
        packaging.refresh_from_db()
        self.assertFalse(packaging.is_active)
        activate = self.client.post(f'/api/medicine/packaging/{packaging.id}/activate/')
        packaging.refresh_from_db()

        self.assertEqual(deactivate.status_code, status.HTTP_200_OK)
        self.assertFalse(deactivate.data['is_active'])
        self.assertEqual(activate.status_code, status.HTTP_200_OK)
        self.assertTrue(activate.data['is_active'])
        self.assertTrue(packaging.is_active)

    def test_platform_administrators_can_manage_shared_packaging(self):
        for admin in (self.admin, self.super_admin):
            with self.subTest(role=admin.role):
                self.client.force_authenticate(user=admin)
                gtin = self.make_gtin(
                    '0601234567890' if admin.role == 'PLATFORM_ADMIN' else '0601234567891'
                )
                create_response = self.client.post('/api/medicine/packaging/', {
                    'medicine_id': str(self.medicine.id),
                    'gtin': gtin,
                    'packaging_level': 'PACK',
                    'conversion_factor': 10,
                })
                self.assertEqual(create_response.status_code, status.HTTP_201_CREATED)
                packaging = MedicinePackaging.objects.get(gtin=gtin)

                update_response = self.client.patch(
                    f'/api/medicine/packaging/{packaging.id}/',
                    {'conversion_factor': 24},
                )
                deactivate_response = self.client.post(
                    f'/api/medicine/packaging/{packaging.id}/deactivate/'
                )
                activate_response = self.client.post(
                    f'/api/medicine/packaging/{packaging.id}/activate/'
                )

                self.assertEqual(update_response.status_code, status.HTTP_200_OK)
                self.assertEqual(deactivate_response.status_code, status.HTTP_200_OK)
                self.assertEqual(activate_response.status_code, status.HTTP_200_OK)
                packaging.refresh_from_db()
                self.assertEqual(packaging.conversion_factor, 24)
                self.assertTrue(packaging.is_active)

    def test_gtin_lookup_returns_packaging_and_medicine(self):
        packaging = self.create_packaging()
        self.set_admin()

        response = self.client.get(
            '/api/medicine/packaging/lookup/',
            {'gtin': packaging.gtin},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['gtin'], packaging.gtin)
        self.assertEqual(response.data['medicine']['id'], str(self.medicine.id))
        self.assertEqual(response.data['medicine']['generic_name'], self.medicine.generic_name)

    def test_gtin_lookup_normalizes_whitespace_and_hyphens(self):
        packaging = self.create_packaging()
        self.set_admin()
        formatted_gtin = f' {packaging.gtin[:3]}-{packaging.gtin[3:]} '

        response = self.client.get(
            '/api/medicine/packaging/lookup/',
            {'gtin': formatted_gtin},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['gtin'], packaging.gtin)

    def test_gtin_lookup_returns_404_for_unknown_gtin(self):
        self.set_admin()
        unknown_gtin = self.make_gtin('0601234567891')

        response = self.client.get(
            '/api/medicine/packaging/lookup/',
            {'gtin': unknown_gtin},
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_gtin_lookup_returns_404_for_inactive_gtin(self):
        packaging = self.create_packaging(is_active=False)
        self.set_admin()

        response = self.client.get(
            '/api/medicine/packaging/lookup/',
            {'gtin': packaging.gtin},
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_authenticated_pharmacy_users_can_list_and_lookup_shared_packaging(self):
        packaging = self.create_packaging()

        for user in (self.owner, self.manager):
            with self.subTest(role=user.role):
                self.client.force_authenticate(user=user)
                list_response = self.client.get('/api/medicine/packaging/')
                lookup_response = self.client.get(
                    '/api/medicine/packaging/lookup/',
                    {'gtin': packaging.gtin},
                )

                self.assertEqual(list_response.status_code, status.HTTP_200_OK)
                self.assertEqual(lookup_response.status_code, status.HTTP_200_OK)
                self.assertEqual(lookup_response.data['gtin'], packaging.gtin)

    def test_gtin_lookup_rejects_invalid_gtin(self):
        self.set_admin()

        response = self.client.get(
            '/api/medicine/packaging/lookup/',
            {'gtin': '123456'},
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('gtin', response.data)

    def test_create_rejects_duplicate_gtin(self):
        packaging = self.create_packaging()
        self.set_admin()

        response = self.client.post('/api/medicine/packaging/', {
            'medicine_id': str(self.other_medicine.id),
            'gtin': packaging.gtin,
            'packaging_level': 'PACK',
            'conversion_factor': 10,
        })

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('gtin', response.data)

    def test_create_rejects_invalid_conversion_factors(self):
        self.set_admin()
        invalid_payloads = (
            {
                'medicine_id': str(self.medicine.id),
                'gtin': self.make_gtin('0601234567891'),
                'packaging_level': 'PACK',
                'conversion_factor': 0,
            },
            {
                'medicine_id': str(self.other_medicine.id),
                'gtin': self.make_gtin('0601234567892'),
                'packaging_level': 'STRIP',
                'conversion_factor': 2,
            },
        )

        for payload in invalid_payloads:
            with self.subTest(packaging_level=payload['packaging_level']):
                response = self.client.post('/api/medicine/packaging/', payload)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unauthenticated_requests_are_rejected(self):
        response = self.client.get('/api/medicine/packaging/')
        lookup_response = self.client.get(
            '/api/medicine/packaging/lookup/',
            {'gtin': self.make_gtin('0601234567890')},
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(lookup_response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_pharmacy_staff_cannot_modify_global_packaging(self):
        self.client.force_authenticate(user=self.staff)
        gtin = self.make_gtin('0601234567890')
        create_response = self.client.post('/api/medicine/packaging/', {
            'medicine_id': str(self.medicine.id),
            'gtin': gtin,
            'packaging_level': 'PACK',
            'conversion_factor': 10,
        })
        packaging = self.create_packaging()
        update_response = self.client.patch(
            f'/api/medicine/packaging/{packaging.id}/',
            {'conversion_factor': 20},
        )

        self.assertEqual(create_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(update_response.status_code, status.HTTP_403_FORBIDDEN)

    def test_pharmacy_owners_and_managers_cannot_manage_shared_packaging(self):
        pharmacy_medicine = Medicine.objects.create(
            generic_name='Owner Submitted Packaging Medicine',
            strength='250mg',
            dosage_form='TABLET',
            created_by=self.owner,
            created_by_pharmacy=self.pharmacy,
            source='PHARMACY',
        )
        packaging = self.create_packaging(
            medicine=pharmacy_medicine,
            body='0601234567891',
        )

        for user, gtin_body in (
            (self.owner, '0601234567892'),
            (self.manager, '0601234567893'),
        ):
            with self.subTest(role=user.role):
                self.client.force_authenticate(user=user)
                create_response = self.client.post('/api/medicine/packaging/', {
                    'medicine_id': str(pharmacy_medicine.id),
                    'gtin': self.make_gtin(gtin_body),
                    'packaging_level': 'PACK',
                    'conversion_factor': 10,
                })
                update_response = self.client.patch(
                    f'/api/medicine/packaging/{packaging.id}/',
                    {'conversion_factor': 20},
                )
                put_response = self.client.put(
                    f'/api/medicine/packaging/{packaging.id}/',
                    {
                        'gtin': packaging.gtin,
                        'packaging_level': packaging.packaging_level,
                        'conversion_factor': 20,
                        'is_active': packaging.is_active,
                    },
                )
                deactivate_response = self.client.post(
                    f'/api/medicine/packaging/{packaging.id}/deactivate/'
                )
                activate_response = self.client.post(
                    f'/api/medicine/packaging/{packaging.id}/activate/'
                )

                self.assertEqual(create_response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(update_response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(put_response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(deactivate_response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(activate_response.status_code, status.HTTP_403_FORBIDDEN)

        packaging.refresh_from_db()
        self.assertEqual(packaging.conversion_factor, 10)
        self.assertTrue(packaging.is_active)
