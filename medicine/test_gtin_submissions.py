from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from inventory.models import (
    PharmacyInventoryItem,
    PharmacyInventoryUnitConfiguration,
    PharmacyPackagingGTINMapping,
)
from medicine.models import Medicine, MedicinePackaging, MedicinePackagingGTINSubmission
from pharmacy.models import PharmacyBrand, PharmacyMembership


User = get_user_model()


class MedicinePackagingGTINSubmissionApiTests(TestCase):
    SUBMISSIONS_URL = '/api/medicine/packaging-submissions/'

    @staticmethod
    def make_gtin(body):
        weighted_sum = sum(
            int(digit) * (3 if index % 2 == 0 else 1)
            for index, digit in enumerate(reversed(body))
        )
        return f'{body}{(10 - weighted_sum % 10) % 10}'

    def setUp(self):
        self.owner = User.objects.create_user(
            email='gtin-contributor@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.other_owner = User.objects.create_user(
            email='gtin-other-contributor@example.com',
            password='testpass123!',
            role='PHARMACY_OWNER',
        )
        self.admin = User.objects.create_user(
            email='gtin-reviewer@example.com',
            password='testpass123!',
            role='PLATFORM_ADMIN',
        )
        self.pharmacy = PharmacyBrand.objects.create(
            owner=self.owner,
            legal_name='GTIN Submission Pharmacy',
            brand_name='GTIN Submission Pharmacy',
        )
        self.other_pharmacy = PharmacyBrand.objects.create(
            owner=self.other_owner,
            legal_name='Other GTIN Submission Pharmacy',
            brand_name='Other GTIN Submission Pharmacy',
        )
        self.medicine = self.make_medicine('Primary')
        self.other_medicine = self.make_medicine('Other')
        self.client = APIClient()

    def make_medicine(self, suffix):
        return Medicine.objects.create(
            generic_name=f'GTIN Submission Medicine {suffix}',
            strength='500mg',
            dosage_form='TABLET',
        )

    def make_payload(self, gtin_body='0601234567890', medicine=None, **changes):
        payload = {
            'medicine_id': str((medicine or self.medicine).pk),
            'gtin': self.make_gtin(gtin_body),
            'packaging_description': 'Box containing 10 strips',
            'unit_role': 'BASE',
        }
        payload.update(changes)
        return payload

    def test_valid_gtin_is_saved_as_pending_contribution(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        submission = MedicinePackagingGTINSubmission.objects.get()
        self.assertEqual(submission.status, 'PENDING')
        self.assertEqual(submission.medicine, self.medicine)
        self.assertEqual(submission.pharmacy, self.pharmacy)
        self.assertEqual(submission.submitted_by, self.owner)
        self.assertEqual(response.data['unit_role'], 'BASE')
        self.assertFalse(MedicinePackaging.objects.filter(gtin=submission.gtin).exists())

    def test_simple_gtin_submission_needs_no_packaging_metadata_and_stays_private(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(
                packaging_description='',
                unit_role='',
            ),
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        submission = MedicinePackagingGTINSubmission.objects.get()
        self.assertEqual(submission.medicine, self.medicine)
        self.assertEqual(submission.packaging_description, '')
        self.assertEqual(submission.intended_unit_role, '')
        self.assertTrue(response.data['private_available'])
        self.assertFalse(MedicinePackaging.objects.filter(gtin=submission.gtin).exists())

    def test_greenbook_search_returns_identifiable_medicine_and_submission_accepts_its_id(self):
        medicine = Medicine.objects.create(
            generic_name='Searchable Green Book Ingredient',
            brand_name='Searchable Green Book Brand',
            strength='250mg',
            dosage_form='CAPSULE',
            route='ORAL',
            manufacturer='Searchable Green Book Manufacturer',
            pack_size=24,
            pack_size_unit='PACK',
            nafdac_registration='A4-SEARCH-001',
            source='PUBLIC_DATABASE',
        )
        self.client.force_authenticate(user=self.owner)

        search = self.client.get(
            '/api/medicine/medicines/search/',
            {'q': 'Searchable Green Book Manufacturer'},
        )

        self.assertEqual(search.status_code, 200, search.data)
        result = next(
            entry for entry in search.data
            if entry['id'] == str(medicine.pk)
        )
        self.assertEqual(result['manufacturer'], medicine.manufacturer)
        self.assertEqual(result['pack_size'], medicine.pack_size)
        self.assertEqual(result['nafdac_registration'], medicine.nafdac_registration)

        submission = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(medicine=medicine),
            format='json',
        )

        self.assertEqual(submission.status_code, 201, submission.data)
        self.assertEqual(
            MedicinePackagingGTINSubmission.objects.get().medicine_id,
            medicine.pk,
        )

    def test_greenbook_search_matches_other_catalogue_fields(self):
        medicine = Medicine.objects.create(
            generic_name='Distinct Search Ingredient',
            brand_name='Distinct Search Brand',
            strength='125mg',
            dosage_form='CAPSULE',
            route='ORAL',
            manufacturer='Distinct Search Manufacturer',
            pack_size=24,
            pack_size_unit='PACK',
            nafdac_registration='A4-DISTINCT-002',
            source='PUBLIC_DATABASE',
        )
        self.client.force_authenticate(user=self.owner)

        for search_term in (
            'Distinct Search Brand',
            '125mg',
            'CAPSULE',
            'ORAL',
            'PACK',
            'A4-DISTINCT-002',
        ):
            with self.subTest(search_term=search_term):
                response = self.client.get(
                    '/api/medicine/medicines/search/',
                    {'q': search_term},
                )
                self.assertEqual(response.status_code, 200, response.data)
                self.assertIn(
                    str(medicine.pk),
                    {entry['id'] for entry in response.data},
                )

    def test_new_submission_is_private_and_resolves_for_only_the_submitting_pharmacy(self):
        inventory_item = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=self.medicine,
            selling_price='100.00',
        )
        PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=inventory_item,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )

        self.client.force_authenticate(user=self.owner)
        submission = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(unit_role='SUB_UNIT'),
            format='json',
        )
        self.assertEqual(submission.status_code, 201, submission.data)
        self.assertTrue(submission.data['private_available'])

        private_lookup = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': submission.data['gtin'], 'pharmacy_id': str(self.pharmacy.pk)},
        )
        self.assertEqual(private_lookup.status_code, 200, private_lookup.data)
        self.assertEqual(private_lookup.data['source'], 'PRIVATE')
        self.assertEqual(private_lookup.data['medicine']['id'], str(self.medicine.pk))
        self.assertEqual(private_lookup.data['unit_role'], 'SUB_UNIT')
        self.assertEqual(private_lookup.data['base_unit_name'], 'Pack')
        self.assertEqual(private_lookup.data['sub_unit_name'], 'Strip')
        self.assertEqual(private_lookup.data['sub_units_per_base'], 10)

        self.client.force_authenticate(user=self.other_owner)
        isolated_lookup = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': submission.data['gtin'], 'pharmacy_id': str(self.other_pharmacy.pk)},
        )
        self.assertEqual(isolated_lookup.status_code, 404)

    def test_rejected_submission_remains_private_and_admin_can_block_it(self):
        self.client.force_authenticate(user=self.owner)
        submitted = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )
        submission_id = submitted.data['submission_id']

        self.client.force_authenticate(user=self.admin)
        rejected = self.client.post(
            f'{self.SUBMISSIONS_URL}{submission_id}/reject/',
            {'review_note': 'Packaging could not be verified.'},
            format='json',
        )
        self.assertEqual(rejected.status_code, 200, rejected.data)

        self.client.force_authenticate(user=self.owner)
        rejected_lookup = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': submitted.data['gtin'], 'pharmacy_id': str(self.pharmacy.pk)},
        )
        self.assertEqual(rejected_lookup.status_code, 200)
        self.assertEqual(rejected_lookup.data['submission_status'], 'REJECTED')

        self.client.force_authenticate(user=self.admin)
        blocked = self.client.post(
            f'{self.SUBMISSIONS_URL}{submission_id}/block-local-use/',
            {'blocked_reason': 'Serious manufacturer discrepancy.'},
            format='json',
        )
        self.assertEqual(blocked.status_code, 200, blocked.data)
        self.assertEqual(blocked.data['local_use_status'], 'BLOCKED')

        self.client.force_authenticate(user=self.owner)
        blocked_lookup = self.client.get(
            '/api/inventory/packaging-gtin-mappings/lookup/',
            {'gtin': submitted.data['gtin'], 'pharmacy_id': str(self.pharmacy.pk)},
        )
        self.assertEqual(blocked_lookup.status_code, 404)

    def test_gtin_is_normalized_and_invalid_check_digit_is_rejected(self):
        self.client.force_authenticate(user=self.owner)
        valid_gtin = self.make_gtin('0601234567890')
        response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(gtin_body='0601234567890', gtin=f' {valid_gtin[:4]}-{valid_gtin[4:]} '),
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(MedicinePackagingGTINSubmission.objects.get().gtin, valid_gtin)

        invalid_gtin = f'{valid_gtin[:-1]}{(int(valid_gtin[-1]) + 1) % 10}'
        invalid_response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(gtin_body='0601234567891', gtin=invalid_gtin),
            format='json',
        )
        self.assertEqual(invalid_response.status_code, 400)
        self.assertIn('gtin', invalid_response.data)

    def test_duplicate_existing_gtin_returns_existing_record(self):
        gtin = self.make_gtin('0601234567890')
        packaging = MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=gtin,
            packaging_level='PACK',
            conversion_factor=10,
        )
        self.client.force_authenticate(user=self.owner)

        response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(gtin=gtin),
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['result'], 'existing_packaging')
        self.assertEqual(response.data['packaging']['id'], str(packaging.pk))
        self.assertEqual(MedicinePackagingGTINSubmission.objects.count(), 0)

    def test_pending_duplicate_returns_safe_existing_summary(self):
        self.client.force_authenticate(user=self.owner)
        payload = self.make_payload()
        first_response = self.client.post(self.SUBMISSIONS_URL, payload, format='json')
        self.client.force_authenticate(user=self.other_owner)
        duplicate_response = self.client.post(self.SUBMISSIONS_URL, payload, format='json')

        self.assertEqual(first_response.status_code, 201)
        self.assertEqual(duplicate_response.status_code, 201)
        self.assertEqual(duplicate_response.data['result'], 'submitted')
        self.assertTrue(duplicate_response.data['private_available'])
        self.assertNotIn('pharmacy', duplicate_response.data)
        self.assertNotIn('submitted_by', duplicate_response.data)
        self.assertEqual(MedicinePackagingGTINSubmission.objects.count(), 2)

    def test_gtin_associated_with_another_medicine_is_conflict(self):
        gtin = self.make_gtin('0601234567890')
        MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=gtin,
            packaging_level='PACK',
            conversion_factor=10,
        )
        self.client.force_authenticate(user=self.owner)

        response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(gtin=gtin, medicine=self.other_medicine),
            format='json',
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(MedicinePackagingGTINSubmission.objects.count(), 0)

    def test_pending_gtin_cannot_be_submitted_for_a_different_medicine(self):
        self.client.force_authenticate(user=self.owner)
        first = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )
        conflict = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(medicine=self.other_medicine),
            format='json',
        )

        self.assertEqual(first.status_code, 201)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(MedicinePackagingGTINSubmission.objects.count(), 1)

    def test_submission_requires_authenticated_approved_pharmacy_user(self):
        unauthenticated = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )
        self.assertEqual(unauthenticated.status_code, 401)

        unapproved_staff = User.objects.create_user(
            email='gtin-unapproved-staff@example.com',
            password='testpass123!',
            role='PHARMACIST',
        )
        self.client.force_authenticate(user=unapproved_staff)
        denied = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )
        self.assertEqual(denied.status_code, 403)

    def test_staff_must_select_between_multiple_approved_pharmacies(self):
        staff = User.objects.create_user(
            email='gtin-multi-pharmacy-staff@example.com',
            password='testpass123!',
            role='PHARMACIST',
        )
        for pharmacy in (self.pharmacy, self.other_pharmacy):
            PharmacyMembership.objects.create(
                user=staff,
                pharmacy=pharmacy,
                role='PHARMACIST',
                status='APPROVED',
            )
        self.client.force_authenticate(user=staff)

        response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('pharmacy_id', response.data)

    def test_admin_can_approve_and_approved_gtin_is_usable_for_mapping_and_lookup(self):
        self.client.force_authenticate(user=self.owner)
        submission_response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )
        submission_id = submission_response.data['submission_id']
        self.client.force_authenticate(user=self.admin)

        approval = self.client.post(
            f'{self.SUBMISSIONS_URL}{submission_id}/approve/',
            {},
            format='json',
        )

        self.assertEqual(approval.status_code, 200, approval.data)
        packaging = MedicinePackaging.objects.get(
            gtin=self.make_gtin('0601234567890'),
        )
        self.assertEqual(packaging.medicine, self.medicine)
        self.assertTrue(packaging.is_active)
        self.assertEqual(packaging.packaging_level, 'OTHER')
        self.assertEqual(packaging.custom_name, 'Box containing 10 strips')
        self.assertEqual(approval.data['submission']['status'], 'APPROVED')

        inventory_item = PharmacyInventoryItem.objects.create(
            pharmacy=self.pharmacy,
            medicine=self.medicine,
            selling_price='100.00',
        )
        configuration = PharmacyInventoryUnitConfiguration.objects.create(
            inventory_item=inventory_item,
            base_unit_name='Pack',
            sub_unit_name='Strip',
            sub_units_per_base=10,
        )
        mapping = PharmacyPackagingGTINMapping.objects.create(
            configuration=configuration,
            packaging=packaging,
            unit_role='BASE',
        )
        lookup = self.client.get(
            '/api/medicine/packaging/lookup/',
            {'gtin': packaging.gtin},
        )
        self.assertEqual(lookup.status_code, 200, lookup.data)
        self.assertEqual(lookup.data['id'], str(packaging.pk))
        self.assertEqual(mapping.unit_role, 'BASE')

    def test_admin_can_list_all_submissions_and_filter_by_review_status(self):
        self.client.force_authenticate(user=self.owner)
        pending = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(gtin_body='0601234567890'),
            format='json',
        )
        approved = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(
                gtin_body='0601234567891',
                packaging_description='Approved manufacturer pack',
            ),
            format='json',
        )
        rejected = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(
                gtin_body='0601234567892',
                packaging_description='Rejected manufacturer pack',
            ),
            format='json',
        )
        self.client.force_authenticate(user=self.admin)
        self.client.post(
            f"{self.SUBMISSIONS_URL}{approved.data['submission_id']}/approve/",
            {},
            format='json',
        )
        self.client.post(
            f"{self.SUBMISSIONS_URL}{rejected.data['submission_id']}/reject/",
            {'review_note': 'Unable to verify this GTIN.'},
            format='json',
        )

        listing = self.client.get(self.SUBMISSIONS_URL)
        pending_only = self.client.get(self.SUBMISSIONS_URL, {'status': 'PENDING'})
        approved_only = self.client.get(self.SUBMISSIONS_URL, {'status': 'APPROVED'})
        rejected_only = self.client.get(self.SUBMISSIONS_URL, {'status': 'REJECTED'})
        invalid_filter = self.client.get(self.SUBMISSIONS_URL, {'status': 'UNKNOWN'})

        self.assertEqual(listing.status_code, 200, listing.data)
        self.assertEqual(len(listing.data), 3)
        self.assertEqual(pending_only.status_code, 200)
        self.assertEqual([entry['id'] for entry in pending_only.data], [pending.data['submission_id']])
        self.assertEqual(approved_only.status_code, 200)
        self.assertEqual([entry['id'] for entry in approved_only.data], [approved.data['submission_id']])
        self.assertEqual(rejected_only.status_code, 200)
        self.assertEqual([entry['id'] for entry in rejected_only.data], [rejected.data['submission_id']])
        self.assertEqual(invalid_filter.status_code, 400)
        self.assertIn('status', invalid_filter.data)
        self.assertEqual(
            listing.data[0]['medicine_details']['id'],
            str(self.medicine.pk),
        )
        self.assertEqual(listing.data[0]['pharmacy_name'], self.pharmacy.brand_name)
        self.assertEqual(listing.data[0]['submitted_by_email'], self.owner.email)

    def test_approval_activates_existing_same_medicine_packaging(self):
        gtin = self.make_gtin('0601234567890')
        packaging = MedicinePackaging.objects.create(
            medicine=self.medicine,
            gtin=gtin,
            packaging_level='PACK',
            conversion_factor=10,
            is_active=False,
        )
        submission = MedicinePackagingGTINSubmission.objects.create(
            medicine=self.medicine,
            gtin=gtin,
            packaging_description='Manufacturer pack',
            intended_unit_role='BASE',
            pharmacy=self.pharmacy,
            submitted_by=self.owner,
        )

        approved_packaging = submission.approve(self.admin)
        packaging.refresh_from_db()

        self.assertEqual(approved_packaging.pk, packaging.pk)
        self.assertTrue(packaging.is_active)
        self.assertEqual(packaging.packaging_level, 'PACK')

    def test_admin_can_reject_without_creating_shared_packaging(self):
        self.client.force_authenticate(user=self.owner)
        submission_response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )
        submission_id = submission_response.data['submission_id']
        self.client.force_authenticate(user=self.admin)

        response = self.client.post(
            f'{self.SUBMISSIONS_URL}{submission_id}/reject/',
            {'review_note': 'GTIN could not be confirmed on the package.'},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'REJECTED')
        self.assertEqual(
            response.data['review_note'],
            'GTIN could not be confirmed on the package.',
        )
        self.assertFalse(
            MedicinePackaging.objects.filter(
                gtin=self.make_gtin('0601234567890'),
            ).exists()
        )

        self.client.force_authenticate(user=self.owner)
        repeated_submission = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )
        self.assertEqual(repeated_submission.status_code, 200)
        self.assertEqual(repeated_submission.data['result'], 'existing_submission')
        self.assertEqual(repeated_submission.data['status'], 'REJECTED')

    def test_pharmacy_cannot_review_or_read_another_submission(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(),
            format='json',
        )
        submission_id = response.data['submission_id']
        owner_listing = self.client.get(self.SUBMISSIONS_URL)
        self.assertEqual(owner_listing.status_code, 200)
        self.assertEqual(len(owner_listing.data), 1)
        self.assertEqual(owner_listing.data[0]['id'], submission_id)

        self.client.force_authenticate(user=self.other_owner)

        detail = self.client.get(f'{self.SUBMISSIONS_URL}{submission_id}/')
        approve = self.client.post(f'{self.SUBMISSIONS_URL}{submission_id}/approve/')
        listing = self.client.get(self.SUBMISSIONS_URL)

        self.assertEqual(detail.status_code, 403)
        self.assertEqual(approve.status_code, 403)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.data), 0)

    def test_staff_submission_history_requires_context_for_multiple_pharmacies(self):
        staff = User.objects.create_user(
            email='gtin-history-multi-pharmacy@example.com',
            password='testpass123!',
            role='PHARMACIST',
        )
        for pharmacy in (self.pharmacy, self.other_pharmacy):
            PharmacyMembership.objects.create(
                user=staff,
                pharmacy=pharmacy,
                role='PHARMACIST',
                status='APPROVED',
            )

        self.client.force_authenticate(user=staff)
        ambiguous = self.client.get(self.SUBMISSIONS_URL)
        first_submission = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(
                gtin_body='0601234567891',
                pharmacy_id=str(self.pharmacy.pk),
            ),
            format='json',
        )
        second_submission = self.client.post(
            self.SUBMISSIONS_URL,
            self.make_payload(
                gtin_body='0601234567892',
                pharmacy_id=str(self.other_pharmacy.pk),
            ),
            format='json',
        )
        selected = self.client.get(
            self.SUBMISSIONS_URL,
            {'pharmacy_id': str(self.pharmacy.pk)},
        )
        other_selected = self.client.get(
            self.SUBMISSIONS_URL,
            {'pharmacy_id': str(self.other_pharmacy.pk)},
        )

        self.assertEqual(ambiguous.status_code, 400)
        self.assertIn('pharmacy_id', ambiguous.data)
        self.assertEqual(first_submission.status_code, 201, first_submission.data)
        self.assertEqual(second_submission.status_code, 201, second_submission.data)
        self.assertEqual(selected.status_code, 200)
        self.assertEqual(
            [entry['id'] for entry in selected.data],
            [first_submission.data['submission_id']],
        )
        self.assertEqual(other_selected.status_code, 200)
        self.assertEqual(
            [entry['id'] for entry in other_selected.data],
            [second_submission.data['submission_id']],
        )

    def test_pharmacy_cannot_modify_shared_packaging_directly(self):
        self.client.force_authenticate(user=self.owner)

        response = self.client.post('/api/medicine/packaging/', {
            'medicine_id': str(self.medicine.pk),
            'gtin': self.make_gtin('0601234567890'),
            'packaging_level': 'PACK',
            'conversion_factor': 1,
        })

        self.assertEqual(response.status_code, 403)
