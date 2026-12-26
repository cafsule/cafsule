"""Serializers for the global medicine catalog."""

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from .models import Medicine, MedicinePackaging, MedicinePackagingGTINSubmission


class PharmacyMedicineSerializer(serializers.ModelSerializer):
    """Public-facing catalog serializer shown to pharmacy users."""

    class Meta:
        model = Medicine
        fields = (
            'id',
            'generic_name',
            'brand_name',
            'strength',
            'dosage_form',
            'route',
            'manufacturer',
            'pack_size',
            'pack_size_unit',
            'description',
            'nafdac_registration',
        )
        read_only_fields = fields


class AdminMedicineSerializer(serializers.ModelSerializer):
    """Admin-facing serializer exposing provenance metadata."""

    creator_name = serializers.SerializerMethodField()
    creator_role = serializers.SerializerMethodField()
    creator_pharmacy = serializers.SerializerMethodField()

    class Meta:
        model = Medicine
        fields = (
            'id',
            'generic_name',
            'brand_name',
            'strength',
            'dosage_form',
            'route',
            'manufacturer',
            'pack_size',
            'pack_size_unit',
            'description',
            'nafdac_registration',
            'source',
            'verification_status',
            'created_by',
            'creator_name',
            'creator_role',
            'created_by_pharmacy',
            'creator_pharmacy',
            'created_at',
            'updated_at',
        )
        read_only_fields = fields

    def get_creator_name(self, obj):
        if obj.created_by:
            return obj.created_by.get_full_name() or obj.created_by.email
        return None

    def get_creator_role(self, obj):
        if obj.created_by:
            return obj.created_by.role
        return None

    def get_creator_pharmacy(self, obj):
        if obj.created_by_pharmacy:
            return obj.created_by_pharmacy.brand_name
        return None


class MedicineListSerializer(PharmacyMedicineSerializer):
    """Backward-compatible alias for catalog list responses."""

    class Meta(PharmacyMedicineSerializer.Meta):
        fields = (
            'id',
            'generic_name',
            'brand_name',
            'strength',
            'dosage_form',
            'route',
        )
        read_only_fields = fields


class MedicineSearchSerializer(PharmacyMedicineSerializer):
    """Search results include catalogue fields useful for identifying similar products."""

    class Meta(PharmacyMedicineSerializer.Meta):
        fields = (
            'id',
            'generic_name',
            'brand_name',
            'strength',
            'dosage_form',
            'route',
            'manufacturer',
            'pack_size',
            'pack_size_unit',
            'nafdac_registration',
        )
        read_only_fields = fields


class MedicineDetailSerializer(AdminMedicineSerializer):
    """Backward-compatible alias for detailed admin responses."""

    pass


class PlatformMedicineSerializer(AdminMedicineSerializer):
    """Admin list/detail serializer for platform medicine endpoints."""

    pass


class MedicineCreateSerializer(serializers.ModelSerializer):
    """Serializer for creating global catalog entries."""

    class Meta:
        model = Medicine
        fields = (
            'generic_name',
            'brand_name',
            'strength',
            'dosage_form',
            'route',
            'manufacturer',
            'pack_size',
            'pack_size_unit',
            'description',
            'nafdac_registration',
        )

    def create(self, validated_data):
        request = self.context.get('request')
        user = request.user if request else None
        created_by_pharmacy = self.context.get('created_by_pharmacy')
        source = self.context.get('source')
        if source is None:
            source = 'ADMIN' if user and user.role in {'SUPER_ADMIN', 'PLATFORM_ADMIN'} else 'PHARMACY'

        try:
            medicine, _ = Medicine.get_or_create_global(
                created_by=user,
                created_by_pharmacy=created_by_pharmacy,
                source=source,
                **validated_data,
            )
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            raise serializers.ValidationError(detail) from error
        return medicine


class MedicineUpdateSerializer(AdminMedicineSerializer):
    """Admin update serializer with immutable provenance in its response."""

    class Meta(AdminMedicineSerializer.Meta):
        read_only_fields = (
            'id',
            'source',
            'verification_status',
            'created_by',
            'creator_name',
            'creator_role',
            'created_by_pharmacy',
            'creator_pharmacy',
            'created_at',
            'updated_at',
        )


class MedicinePackagingSerializer(serializers.ModelSerializer):
    """Read and write representation for global medicine packaging records."""

    medicine = PharmacyMedicineSerializer(read_only=True)
    medicine_id = serializers.PrimaryKeyRelatedField(
        queryset=Medicine.objects.all(),
        source='medicine',
        write_only=True,
        required=True,
    )

    class Meta:
        model = MedicinePackaging
        fields = (
            'id',
            'medicine',
            'medicine_id',
            'gtin',
            'packaging_level',
            'custom_name',
            'conversion_factor',
            'is_active',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'medicine', 'created_at', 'updated_at')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance is not None:
            self.fields['medicine_id'].required = False
            self.fields['medicine_id'].read_only = True

    @staticmethod
    def _raise_validation_error(error):
        detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
        raise serializers.ValidationError(detail) from error

    def create(self, validated_data):
        try:
            return super().create(validated_data)
        except DjangoValidationError as error:
            self._raise_validation_error(error)

    def update(self, instance, validated_data):
        try:
            return super().update(instance, validated_data)
        except DjangoValidationError as error:
            self._raise_validation_error(error)


class MedicinePackagingGTINSubmissionCreateSerializer(serializers.ModelSerializer):
    medicine_id = serializers.PrimaryKeyRelatedField(
        queryset=Medicine.objects.all(),
        source='medicine',
    )
    gtin = serializers.CharField(validators=[])
    unit_role = serializers.ChoiceField(
        choices=MedicinePackagingGTINSubmission.UNIT_ROLE_CHOICES,
        source='intended_unit_role',
        required=False,
        allow_blank=True,
        default='',
    )
    packaging_description = serializers.CharField(
        required=False,
        allow_blank=True,
        default='',
        max_length=100,
    )

    class Meta:
        model = MedicinePackagingGTINSubmission
        fields = (
            'medicine_id',
            'gtin',
            'packaging_description',
            'unit_role',
        )

    def validate_gtin(self, value):
        normalized = MedicinePackaging.normalize_gtin(value)
        if not MedicinePackaging.is_valid_gtin(normalized):
            raise serializers.ValidationError(
                'Enter a valid GTIN-8, GTIN-12, GTIN-13, or GTIN-14 '
                'including its check digit.'
            )
        return normalized

    def validate_packaging_description(self, value):
        description = value.strip()
        if len(description) > 100:
            raise serializers.ValidationError('Use no more than 100 characters.')
        return description


class MedicinePackagingGTINSubmissionSerializer(serializers.ModelSerializer):
    medicine_id = serializers.UUIDField(read_only=True)
    medicine_details = MedicineSearchSerializer(source='medicine', read_only=True)
    pharmacy_name = serializers.CharField(source='pharmacy.brand_name', read_only=True)
    submitted_by_email = serializers.CharField(
        source='submitted_by.email',
        read_only=True,
        allow_null=True,
    )
    reviewed_by_email = serializers.CharField(
        source='reviewed_by.email',
        read_only=True,
        allow_null=True,
    )
    blocked_by_email = serializers.CharField(
        source='blocked_by.email',
        read_only=True,
        allow_null=True,
    )
    unit_role = serializers.CharField(source='intended_unit_role', read_only=True)
    resulting_packaging_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = MedicinePackagingGTINSubmission
        fields = (
            'id',
            'medicine_id',
            'medicine_details',
            'gtin',
            'packaging_description',
            'unit_role',
            'pharmacy',
            'pharmacy_name',
            'submitted_by',
            'submitted_by_email',
            'submitted_at',
            'status',
            'reviewed_by',
            'reviewed_by_email',
            'reviewed_at',
            'review_note',
            'resulting_packaging_id',
            'local_use_status',
            'blocked_by',
            'blocked_by_email',
            'blocked_at',
            'blocked_reason',
        )
        read_only_fields = fields


class GTINSubmissionReviewSerializer(serializers.Serializer):
    review_note = serializers.CharField(required=False, allow_blank=True, max_length=2000)


class GTINSubmissionBlockSerializer(serializers.Serializer):
    blocked_reason = serializers.CharField(required=True, allow_blank=False, max_length=2000)
