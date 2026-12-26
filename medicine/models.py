"""Global medicine catalog model.

The medicine catalog is platform-wide. Pharmacy inventory items reference a
medicine from this catalog.
"""

import re
import uuid
from django.db import models, transaction
from django.utils import timezone
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator

User = get_user_model()


class Medicine(models.Model):
    """Global catalog of medicines shared across the Cafsule platform."""

    DOSAGE_FORM_CHOICES = (
        ('TABLET', 'Tablet'),
        ('CAPSULE', 'Capsule'),
        ('SYRUP', 'Syrup'),
        ('INJECTION', 'Injection'),
        ('CREAM', 'Cream'),
        ('OINTMENT', 'Ointment'),
        ('LOTION', 'Lotion'),
        ('SUSPENSION', 'Suspension'),
        ('SOLUTION', 'Solution'),
        ('POWDER', 'Powder'),
        ('PATCH', 'Patch'),
        ('OTHER', 'Other'),
    )
    ROUTE_CHOICES = (
        ('ORAL', 'Oral'),
        ('INTRAVENOUS', 'Intravenous'),
        ('INTRAMUSCULAR', 'Intramuscular'),
        ('SUBCUTANEOUS', 'Subcutaneous'),
        ('TOPICAL', 'Topical'),
        ('RECTAL', 'Rectal'),
        ('INHALED', 'Inhaled'),
        ('INTRANASAL', 'Intranasal'),
        ('OTHER', 'Other'),
    )
    PACK_SIZE_UNIT_CHOICES = (
        ('UNIT', 'Unit'),
        ('STRIP', 'Strip'),
        ('PACK', 'Pack'),
        ('BOTTLE', 'Bottle'),
        ('VIAL', 'Vial'),
        ('TUBE', 'Tube'),
        ('JAR', 'Jar'),
        ('ML', 'Milliliter'),
        ('L', 'Liter'),
        ('G', 'Gram'),
        ('KG', 'Kilogram'),
        ('MG', 'Milligram'),
    )
    SOURCE_CHOICES = (
        ('ADMIN', 'Admin'),
        ('PUBLIC_DATABASE', 'Public Database'),
        ('PHARMACY', 'Pharmacy'),
    )
    VERIFICATION_STATUS_CHOICES = (
        ('UNVERIFIED', 'Unverified'),
        ('VERIFIED', 'Verified'),
        ('REJECTED', 'Rejected'),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    identity_key = models.CharField(max_length=64, editable=False)

    created_by_pharmacy = models.ForeignKey(
        'pharmacy.PharmacyBrand',
        on_delete=models.SET_NULL,
        related_name='created_catalog_medicines',
        null=True,
        blank=True,
        help_text='Pharmacy that originally submitted this global medicine record.'
    )

    source = models.CharField(
        max_length=30,
        choices=SOURCE_CHOICES,
        default='ADMIN',
        db_index=True,
        help_text='Origin of the medicine record: admin, public database, or pharmacy submission.'
    )

    verification_status = models.CharField(
        max_length=20,
        choices=VERIFICATION_STATUS_CHOICES,
        default='UNVERIFIED',
        db_index=True,
        help_text='Verification state for the global catalog record.'
    )

    generic_name = models.CharField(
        max_length=400,
        db_index=True,
        help_text='Generic/active ingredient name (e.g., Paracetamol)'
    )

    brand_name = models.CharField(
        max_length=255,
        blank=True,
        db_index=True,
        help_text='Brand name (e.g., Panadol). Can be blank for generic-only.'
    )

    strength = models.CharField(
        max_length=200,
        db_index=True,
        help_text='Strength (e.g., 500mg, 250mg/5ml)'
    )

    dosage_form = models.CharField(
        max_length=30,
        choices=DOSAGE_FORM_CHOICES,
        db_index=True
    )

    route = models.CharField(
        max_length=30,
        choices=ROUTE_CHOICES,
        default='ORAL',
        db_index=True
    )

    manufacturer = models.CharField(
        max_length=255,
        blank=True,
        help_text='Manufacturer name'
    )

    pack_size = models.PositiveIntegerField(
        default=1,
        help_text='Quantity per pack (e.g., 10 tablets per strip)'
    )

    pack_size_unit = models.CharField(
        max_length=30,
        choices=PACK_SIZE_UNIT_CHOICES,
        default='UNIT'
    )

    description = models.TextField(
        blank=True,
        help_text='Additional information about this medicine'
    )

    nafdac_registration = models.CharField(
        max_length=255,
        blank=True,
        help_text='NAFDAC registration number if applicable'
    )

    source_product_id = models.CharField(
        max_length=255,
        blank=True,
        db_index=True,
        help_text='Product identifier from the originating public catalog.'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_medicines'
    )

    class Meta:
        db_table = 'medicine'
        ordering = ['generic_name', 'brand_name', 'strength']
        indexes = [
            models.Index(fields=['generic_name', 'strength', 'dosage_form']),
            models.Index(fields=['brand_name']),
            models.Index(fields=['source', 'verification_status']),
            models.Index(fields=['created_by', 'created_at'])
        ]
        constraints = [
            models.UniqueConstraint(
                fields=('identity_key',),
                name='unique_medicine_identity_key',
            ),
            models.UniqueConstraint(
                fields=('source', 'source_product_id'),
                condition=models.Q(source_product_id__gt=''),
                name='unique_medicine_source_product_id',
            ),
        ]

    def __str__(self):
        brand_part = f" ({self.brand_name})" if self.brand_name else ""
        return f"{self.generic_name} {self.strength}{brand_part} - {self.get_dosage_form_display()}"

    def get_display_name(self):
        name = self.generic_name
        if self.brand_name:
            name = f"{name} / {self.brand_name}"
        name += f" {self.strength} {self.get_dosage_form_display()}"
        return name

    def save(self, *args, **kwargs):
        from .services import medicine_identity_key, normalize_medicine_fields

        identity_fields = normalize_medicine_fields({
            'generic_name': self.generic_name,
            'brand_name': self.brand_name,
            'strength': self.strength,
            'dosage_form': self.dosage_form,
            'route': self.route,
            'manufacturer': self.manufacturer,
            'pack_size': self.pack_size,
            'pack_size_unit': self.pack_size_unit,
        })
        for field, value in identity_fields.items():
            setattr(self, field, value)
        self.identity_key = medicine_identity_key(identity_fields)
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and set(identity_fields).intersection(update_fields):
            kwargs['update_fields'] = set(update_fields) | {'identity_key'}
        super().save(*args, **kwargs)

    @classmethod
    def match_existing(cls, **fields):
        from .services import medicine_identity_key, normalize_medicine_fields

        normalized = normalize_medicine_fields(fields)
        return cls.objects.filter(
            identity_key=medicine_identity_key(normalized)
        ).first()

    @classmethod
    def get_or_create_global(cls, *, created_by=None, created_by_pharmacy=None, source=None, **fields):
        if source is None:
            source = (
                'ADMIN'
                if created_by and created_by.role in {'SUPER_ADMIN', 'PLATFORM_ADMIN'}
                else 'PHARMACY'
            )
        from .services import create_or_get_global_medicine

        return create_or_get_global_medicine(
            fields=fields,
            source=source,
            created_by=created_by,
            created_by_pharmacy=created_by_pharmacy,
        )


class MedicinePackaging(models.Model):
    """Optional GTIN and base-unit conversion for a medicine packaging type."""

    PACKAGING_LEVEL_CHOICES = (
        ('CARTON', 'Carton'),
        ('BOX', 'Box'),
        ('PACK', 'Pack'),
        ('STRIP', 'Strip'),
        ('BLISTER', 'Blister'),
        ('BOTTLE', 'Bottle'),
        ('TUBE', 'Tube'),
        ('VIAL', 'Vial'),
        ('SACHET', 'Sachet'),
        ('JAR', 'Jar'),
        ('AMPOULE', 'Ampoule'),
        ('OTHER', 'Other'),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    medicine = models.ForeignKey(
        Medicine,
        on_delete=models.CASCADE,
        related_name='packagings',
    )
    gtin = models.CharField(max_length=14, unique=True, null=True, blank=True)
    packaging_level = models.CharField(max_length=8, choices=PACKAGING_LEVEL_CHOICES)
    custom_name = models.CharField(max_length=100, blank=True, default='')
    conversion_factor = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'medicine_packaging'
        ordering = ('medicine', 'packaging_level', 'gtin')
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(packaging_level='STRIP', conversion_factor=1)
                    | (
                        ~models.Q(packaging_level='STRIP')
                        & models.Q(conversion_factor__gte=1)
                    )
                ),
                name='medicine_packaging_level_factor_valid',
            ),
            models.CheckConstraint(
                condition=models.Q(packaging_level__in=(
                    'CARTON', 'BOX', 'PACK', 'STRIP', 'BLISTER', 'BOTTLE',
                    'TUBE', 'VIAL', 'SACHET', 'JAR', 'AMPOULE', 'OTHER',
                )),
                name='medicine_packaging_level_valid',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(packaging_level='OTHER', custom_name__gt='')
                    | (~models.Q(packaging_level='OTHER') & models.Q(custom_name=''))
                ),
                name='medicine_packaging_custom_name_valid',
            ),
        ]
        indexes = [
            models.Index(fields=('medicine', 'is_active')),
        ]

    @staticmethod
    def normalize_gtin(value):
        """Remove surrounding/internal whitespace and common printed separators."""
        if not isinstance(value, str):
            return value
        return re.sub(r'[\s-]', '', value)

    @staticmethod
    def is_valid_gtin(value):
        if not isinstance(value, str) or len(value) not in (8, 12, 13, 14):
            return False
        if not re.fullmatch(r'[0-9]+', value):
            return False

        digits_without_check = value[:-1]
        weighted_sum = sum(
            int(digit) * (3 if index % 2 == 0 else 1)
            for index, digit in enumerate(reversed(digits_without_check))
        )
        return (10 - weighted_sum % 10) % 10 == int(value[-1])

    def clean(self):
        super().clean()
        self.gtin = self.normalize_gtin(self.gtin)
        if self.gtin == '':
            self.gtin = None
        self.custom_name = self.custom_name.strip()
        if self.gtin is not None and not self.is_valid_gtin(self.gtin):
            raise ValidationError({
                'gtin': 'Enter a valid GTIN-8, GTIN-12, GTIN-13, or GTIN-14 including its check digit.'
            })
        if self.packaging_level == 'STRIP' and self.conversion_factor != 1:
            raise ValidationError({'conversion_factor': 'A strip must have a conversion factor of 1.'})
        if self.packaging_level == 'OTHER' and not self.custom_name.strip():
            raise ValidationError({'custom_name': 'Enter a name for the other packaging type.'})
        if self.packaging_level != 'OTHER' and self.custom_name:
            raise ValidationError({'custom_name': 'A custom name is only allowed for OTHER packaging.'})

    def save(self, *args, **kwargs):
        self.gtin = self.normalize_gtin(self.gtin)
        if self.gtin == '':
            self.gtin = None
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        packaging_name = (
            self.custom_name
            if self.packaging_level == 'OTHER'
            else self.get_packaging_level_display()
        )
        gtin = f' ({self.gtin})' if self.gtin else ''
        return f'{self.medicine} - {packaging_name}{gtin}'


class MedicinePackagingGTINSubmission(models.Model):
    """A pharmacy-submitted manufacturer GTIN awaiting catalogue review."""

    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
    )
    LOCAL_USE_STATUS_CHOICES = (
        ('ACTIVE', 'Active'),
        ('BLOCKED', 'Blocked'),
    )
    UNIT_ROLE_CHOICES = (
        ('', 'Unspecified'),
        ('BASE', 'Base unit'),
        ('SUB_UNIT', 'Sub-unit'),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    medicine = models.ForeignKey(
        Medicine,
        on_delete=models.PROTECT,
        related_name='packaging_gtin_submissions',
    )
    gtin = models.CharField(max_length=14, db_index=True)
    packaging_description = models.CharField(max_length=100, blank=True, default='')
    intended_unit_role = models.CharField(
        max_length=10,
        choices=UNIT_ROLE_CHOICES,
        blank=True,
        default='',
    )
    pharmacy = models.ForeignKey(
        'pharmacy.PharmacyBrand',
        on_delete=models.PROTECT,
        related_name='medicine_packaging_gtin_submissions',
    )
    submitted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='medicine_packaging_gtin_submissions',
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default='PENDING',
        db_index=True,
    )
    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_medicine_packaging_gtin_submissions',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default='')
    resulting_packaging = models.ForeignKey(
        MedicinePackaging,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='gtin_submissions',
    )
    local_use_status = models.CharField(
        max_length=10,
        choices=LOCAL_USE_STATUS_CHOICES,
        default='ACTIVE',
        db_index=True,
    )
    blocked_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='blocked_medicine_packaging_gtin_submissions',
    )
    blocked_at = models.DateTimeField(null=True, blank=True)
    blocked_reason = models.TextField(blank=True, default='')

    class Meta:
        db_table = 'medicine_packaging_gtin_submission'
        ordering = ('-submitted_at',)
        constraints = [
            models.UniqueConstraint(
                fields=('pharmacy', 'gtin'),
                name='unique_pharmacy_private_gtin_submission',
            ),
        ]

    def clean(self):
        super().clean()
        self.gtin = MedicinePackaging.normalize_gtin(self.gtin)
        self.packaging_description = (self.packaging_description or '').strip()
        errors = {}
        if not MedicinePackaging.is_valid_gtin(self.gtin):
            errors['gtin'] = (
                'Enter a valid GTIN-8, GTIN-12, GTIN-13, or GTIN-14 '
                'including its check digit.'
            )
        shared = MedicinePackaging.objects.filter(gtin=self.gtin).first()
        if shared is not None and shared.medicine_id != self.medicine_id:
            errors['gtin'] = 'This GTIN is already associated with a different medicine.'

        if self.pharmacy_id and self.medicine_id:
            conflicting_claim = type(self).objects.filter(
                gtin=self.gtin,
            ).exclude(pk=self.pk).exclude(medicine_id=self.medicine_id).first()
            if conflicting_claim is not None:
                errors['gtin'] = 'This GTIN cannot be associated with a different medicine.'

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.gtin = MedicinePackaging.normalize_gtin(self.gtin)
        self.packaging_description = (self.packaging_description or '').strip()
        self.full_clean()
        super().save(*args, **kwargs)

    @transaction.atomic
    def approve(self, reviewer):
        if reviewer.role not in {'SUPER_ADMIN', 'PLATFORM_ADMIN'}:
            raise ValidationError('Only platform administrators can approve GTIN submissions.')

        submission = type(self).objects.select_for_update().get(pk=self.pk)
        if submission.status != 'PENDING':
            raise ValidationError('Only pending GTIN submissions can be approved.')
        if not submission.packaging_description or not submission.intended_unit_role:
            raise ValidationError(
                'Add packaging details and a unit role before approving this GTIN into the shared catalogue.'
            )

        packaging = MedicinePackaging.objects.select_for_update().filter(
            gtin=submission.gtin,
        ).first()
        if packaging is not None:
            if packaging.medicine_id != submission.medicine_id:
                raise ValidationError({
                    'gtin': 'This GTIN is already associated with a different medicine.'
                })
            if not packaging.is_active:
                packaging.is_active = True
                packaging.save(update_fields=('is_active', 'updated_at'))
        else:
            packaging = MedicinePackaging.objects.create(
                medicine=submission.medicine,
                gtin=submission.gtin,
                packaging_level='OTHER',
                custom_name=submission.packaging_description,
                # This shared field is required by the legacy schema; local
                # conversions remain exclusively in pharmacy unit configuration.
                conversion_factor=1,
                is_active=True,
            )

        if submission.local_use_status != 'BLOCKED':
            try:
                from inventory.models import (
                    PharmacyInventoryItem,
                    PharmacyPackagingGTINMapping,
                )

                inventory_item = PharmacyInventoryItem.objects.filter(
                    pharmacy=submission.pharmacy,
                    medicine=submission.medicine,
                ).first()
                if inventory_item is not None:
                    configuration = getattr(inventory_item, 'unit_configuration', None)
                    if (
                        configuration is not None
                        and (
                            submission.intended_unit_role == 'BASE'
                            or configuration.sub_unit_name
                        )
                    ):
                        existing_mapping = PharmacyPackagingGTINMapping.objects.filter(
                            configuration=configuration,
                            packaging=packaging,
                        ).first()
                        if existing_mapping is None:
                            PharmacyPackagingGTINMapping.objects.create(
                                configuration=configuration,
                                packaging=packaging,
                                unit_role=submission.intended_unit_role,
                                is_active=True,
                            )
            except ValidationError:
                # The private lookup remains usable from the submission until the
                # pharmacy resolves any local mapping/price conflict.
                pass

        submission.status = 'APPROVED'
        submission.reviewed_by = reviewer
        submission.reviewed_at = timezone.now()
        submission.resulting_packaging = packaging
        submission.save(update_fields=(
            'status',
            'reviewed_by',
            'reviewed_at',
            'resulting_packaging',
        ))
        self.refresh_from_db()
        return packaging

    @transaction.atomic
    def reject(self, reviewer, note=''):
        if reviewer.role not in {'SUPER_ADMIN', 'PLATFORM_ADMIN'}:
            raise ValidationError('Only platform administrators can reject GTIN submissions.')

        submission = type(self).objects.select_for_update().get(pk=self.pk)
        if submission.status != 'PENDING':
            raise ValidationError('Only pending GTIN submissions can be rejected.')

        submission.status = 'REJECTED'
        submission.reviewed_by = reviewer
        submission.reviewed_at = timezone.now()
        submission.review_note = (note or '').strip()
        submission.save(update_fields=(
            'status',
            'reviewed_by',
            'reviewed_at',
            'review_note',
        ))
        self.refresh_from_db()

    @transaction.atomic
    def block_local_use(self, reviewer, reason=''):
        if reviewer.role not in {'SUPER_ADMIN', 'PLATFORM_ADMIN'}:
            raise ValidationError('Only platform administrators can block private GTIN use.')

        submission = type(self).objects.select_for_update().get(pk=self.pk)
        submission.local_use_status = 'BLOCKED'
        submission.blocked_by = reviewer
        submission.blocked_at = timezone.now()
        submission.blocked_reason = (reason or '').strip()
        submission.save(update_fields=(
            'local_use_status',
            'blocked_by',
            'blocked_at',
            'blocked_reason',
        ))
        self.refresh_from_db()
