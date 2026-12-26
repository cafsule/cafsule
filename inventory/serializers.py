"""
Serializers for Inventory models.
"""

import copy
from decimal import Decimal

from rest_framework import serializers
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from django.db.models import Sum
from .models import (
    PharmacyInventoryItem, InventoryBatch, CustomerReturn, 
    InventoryHold, StockReconciliation, PharmacyInventoryUnitConfiguration,
    PharmacyPackagingGTINMapping, PharmacyPackagingPrice
)
from medicine.models import Medicine, MedicinePackaging, MedicinePackagingGTINSubmission
from sales.models import Sale, SaleItem


class PharmacyInventoryUnitConfigurationSerializer(serializers.ModelSerializer):
    inventory_item = serializers.UUIDField(source='inventory_item_id', read_only=True)
    inventory_item_id = serializers.PrimaryKeyRelatedField(
        source='inventory_item',
        queryset=PharmacyInventoryItem.objects.all(),
        write_only=True,
    )
    medicine_id = serializers.UUIDField(source='inventory_item.medicine_id', read_only=True)

    class Meta:
        model = PharmacyInventoryUnitConfiguration
        fields = (
            'id', 'inventory_item', 'inventory_item_id', 'medicine_id',
            'base_unit_name', 'sub_unit_name', 'sub_units_per_base',
            'created_at', 'updated_at',
        )
        read_only_fields = ('id', 'created_at', 'updated_at')

    def validate(self, attrs):
        candidate = (
            copy.copy(self.instance)
            if self.instance
            else PharmacyInventoryUnitConfiguration()
        )
        for field, value in attrs.items():
            setattr(candidate, field, value)
        try:
            candidate.full_clean()
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            raise serializers.ValidationError(detail) from error
        return attrs

    def validate_inventory_item_id(self, value):
        if self.instance and value.pk != self.instance.inventory_item_id:
            raise serializers.ValidationError('The inventory item cannot be changed.')
        return value

    def create(self, validated_data):
        try:
            return super().create(validated_data)
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            raise serializers.ValidationError(detail) from error

    def update(self, instance, validated_data):
        try:
            return super().update(instance, validated_data)
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            raise serializers.ValidationError(detail) from error


class PharmacyPackagingGTINMappingSerializer(serializers.ModelSerializer):
    unit_configuration = serializers.UUIDField(
        source='configuration_id',
        read_only=True,
    )
    configuration_id = serializers.PrimaryKeyRelatedField(
        source='configuration',
        queryset=PharmacyInventoryUnitConfiguration.objects.all(),
        write_only=True,
    )
    packaging_id = serializers.PrimaryKeyRelatedField(
        source='packaging',
        queryset=MedicinePackaging.objects.all(),
        write_only=True,
    )
    packaging_gtin = serializers.CharField(source='packaging.gtin', read_only=True)
    packaging_level = serializers.CharField(
        source='packaging.packaging_level',
        read_only=True,
    )

    class Meta:
        model = PharmacyPackagingGTINMapping
        fields = (
            'id', 'unit_configuration', 'configuration_id', 'packaging_id', 'packaging_gtin',
            'packaging_level', 'unit_role', 'is_active', 'created_at', 'updated_at',
        )
        read_only_fields = ('id', 'created_at', 'updated_at')

    def validate(self, attrs):
        candidate = (
            copy.copy(self.instance)
            if self.instance
            else PharmacyPackagingGTINMapping()
        )
        for field, value in attrs.items():
            setattr(candidate, field, value)
        try:
            candidate.full_clean()
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            raise serializers.ValidationError(detail) from error
        return attrs

    def validate_configuration_id(self, value):
        if self.instance and value.pk != self.instance.configuration_id:
            raise serializers.ValidationError('The unit configuration cannot be changed.')
        return value

    def create(self, validated_data):
        try:
            return super().create(validated_data)
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            raise serializers.ValidationError(detail) from error

    def update(self, instance, validated_data):
        try:
            return super().update(instance, validated_data)
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            raise serializers.ValidationError(detail) from error


class PharmacyPackagingPriceSerializer(serializers.ModelSerializer):
    inventory_item = serializers.UUIDField(source='inventory_item_id', read_only=True)
    inventory_item_id = serializers.PrimaryKeyRelatedField(
        source='inventory_item',
        queryset=PharmacyInventoryItem.objects.all(),
        write_only=True,
    )

    class Meta:
        model = PharmacyPackagingPrice
        fields = (
            'id', 'inventory_item', 'inventory_item_id', 'unit_role',
            'selling_price', 'is_active', 'created_at', 'updated_at',
        )
        read_only_fields = ('id', 'created_at', 'updated_at')

    def validate_selling_price(self, value):
        if value <= 0:
            raise serializers.ValidationError('Selling price must be greater than zero.')
        return value

    def validate(self, attrs):
        inventory_item = attrs.get(
            'inventory_item',
            getattr(self.instance, 'inventory_item', None),
        )
        unit_role = attrs.get('unit_role', getattr(self.instance, 'unit_role', None))
        if inventory_item is None or unit_role not in ('BASE', 'SUB_UNIT'):
            raise serializers.ValidationError('Select an inventory item and a valid unit role.')
        if unit_role == 'SUB_UNIT' and not getattr(
            getattr(inventory_item, 'unit_configuration', None),
            'sub_unit_name',
            '',
        ):
            raise serializers.ValidationError({
                'unit_role': 'Configure a sub-unit before setting its selling price.'
            })
        if self.instance and (
            inventory_item.pk != self.instance.inventory_item_id
            or unit_role != self.instance.unit_role
        ):
            raise serializers.ValidationError(
                'An existing packaging price cannot be moved to another item or role.'
            )
        return attrs


class InventoryBatchListSerializer(serializers.ModelSerializer):
    """Batch details for listing"""
    
    is_expired = serializers.SerializerMethodField()
    days_until_expiry = serializers.ReadOnlyField()
    
    class Meta:
        model = InventoryBatch
        fields = (
            'id', 'batch_number', 'quantity', 'expiry_date',
            'is_expired', 'days_until_expiry', 'cost_per_unit',
            'created_at'
        )
        read_only_fields = ('id', 'created_at')
    
    def get_is_expired(self, obj):
        return obj.is_expired


class InventoryBatchCreateSerializer(serializers.ModelSerializer):
    """Create/update batch"""
    
    class Meta:
        model = InventoryBatch
        fields = ('batch_number', 'quantity', 'expiry_date', 'cost_per_unit')
    
    def validate_quantity(self, value):
        if value < 0:
            raise serializers.ValidationError("Quantity cannot be negative")
        return value
    
    def validate_expiry_date(self, value):
        from django.utils import timezone
        if value < timezone.now().date():
            raise serializers.ValidationError("Expiry date cannot be in the past")
        return value


class DirectInventoryReceiveSerializer(serializers.Serializer):
    inventory_item_id = serializers.PrimaryKeyRelatedField(
        source='inventory_item',
        queryset=PharmacyInventoryItem.objects.all(),
    )
    quantity = serializers.IntegerField(min_value=1)
    unit_role = serializers.ChoiceField(
        choices=PharmacyInventoryUnitConfiguration.UNIT_ROLE_CHOICES,
        required=False,
        allow_blank=True,
        default='',
    )
    gtin = serializers.CharField(required=False, allow_blank=True, max_length=14)
    batch_number = serializers.CharField(max_length=100)
    expiry_date = serializers.DateField()
    cost_per_unit = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal('0.00'),
    )
    notes = serializers.CharField(required=False, allow_blank=True)

    def validate_expiry_date(self, value):
        if value <= timezone.now().date():
            raise serializers.ValidationError('Expiry date must be in the future.')
        return value


class PharmacyInventoryListSerializer(serializers.ModelSerializer):
    """Simplified inventory item listing"""
    
    medicine_display = serializers.SerializerMethodField()
    medicine_id = serializers.UUIDField(read_only=True)
    gtins = serializers.SerializerMethodField()
    pharmacy_name = serializers.CharField(source='pharmacy.brand_name', read_only=True)
    pharmacy_id = serializers.CharField(source='pharmacy.pharmacy_id', read_only=True)
    total_quantity = serializers.ReadOnlyField()
    
    class Meta:
        model = PharmacyInventoryItem
        fields = (
            'id', 'medicine', 'medicine_id', 'medicine_display', 'gtins', 'pharmacy', 'pharmacy_name',
            'pharmacy_id', 'selling_price', 'reorder_level', 'status', 'is_published',
            'total_quantity', 'created_at', 'updated_at'
        )
        read_only_fields = fields
    
    def get_medicine_display(self, obj):
        return obj.medicine.get_display_name()

    def get_gtins(self, obj):
        shared_gtins = (
            packaging.gtin
            for packaging in obj.medicine.packagings.all()
            if packaging.is_active and packaging.gtin
        )
        pharmacy_submissions = getattr(
            obj.pharmacy,
            '_prefetched_objects_cache',
            {},
        ).get('medicine_packaging_gtin_submissions')
        if pharmacy_submissions is None:
            pharmacy_submissions = MedicinePackagingGTINSubmission.objects.filter(
                pharmacy_id=obj.pharmacy_id,
                medicine_id=obj.medicine_id,
                local_use_status='ACTIVE',
            ).only('gtin', 'medicine_id')
        private_gtins = (
            submission.gtin
            for submission in pharmacy_submissions
            if (
                submission.medicine_id == obj.medicine_id
                and submission.local_use_status == 'ACTIVE'
                and submission.gtin
            )
        )
        return sorted(set(shared_gtins).union(private_gtins))


class PharmacyInventoryDetailSerializer(serializers.ModelSerializer):
    """Full inventory item details with batches"""
    
    medicine = serializers.PrimaryKeyRelatedField(
        queryset=Medicine.objects.all()
    )
    medicine_display = serializers.SerializerMethodField()
    gtins = serializers.SerializerMethodField()
    published_by_name = serializers.SerializerMethodField()
    total_quantity = serializers.ReadOnlyField()
    has_expired_stock = serializers.ReadOnlyField()
    batches = InventoryBatchListSerializer(many=True, read_only=True)
    
    class Meta:
        model = PharmacyInventoryItem
        fields = (
            'id', 'pharmacy', 'medicine', 'medicine_display', 'gtins',
            'selling_price', 'reorder_level', 'status', 'is_published', 'published_at',
            'published_by', 'published_by_name', 'total_quantity',
            'has_expired_stock', 'batches', 'created_at', 'updated_at'
        )
        read_only_fields = (
            'id', 'pharmacy', 'is_published', 'published_at', 'published_by',
            'created_at', 'updated_at'
        )
    
    def get_medicine_display(self, obj):
        return obj.medicine.get_display_name()

    get_gtins = PharmacyInventoryListSerializer.get_gtins

    def get_published_by_name(self, obj):
        if obj.published_by:
            return obj.published_by.get_full_name()
        return None


class PharmacyInventoryCreateSerializer(serializers.ModelSerializer):
    """Create inventory item"""
    
    medicine = serializers.PrimaryKeyRelatedField(
        queryset=Medicine.objects.all(),
        required=True
    )
    
    class Meta:
        model = PharmacyInventoryItem
        fields = ('medicine', 'selling_price', 'reorder_level', 'status')
    
    def validate_selling_price(self, value):
        from decimal import Decimal
        if value <= Decimal('0'):
            raise serializers.ValidationError("Selling price must be greater than 0")
        return value
    
    def create(self, validated_data):
        # Add pharmacy from request context
        user = self.context['request'].user
        from pharmacy.models import PharmacyMembership
        
        # Determine which pharmacy this inventory belongs to
        # For PHARMACY_OWNER, use their owned pharmacy
        # For staff, use their approved membership pharmacy
        
        if user.role == 'PHARMACY_OWNER':
            try:
                pharmacy = user.owned_pharmacy_brand
            except:
                raise serializers.ValidationError("You do not own a pharmacy")
        else:
            # Staff must have approved membership
            membership = PharmacyMembership.objects.filter(
                user=user,
                status='APPROVED'
            ).first()
            if not membership:
                raise serializers.ValidationError("You are not an approved member of any pharmacy")
            pharmacy = membership.pharmacy
        
        # Check for duplicate
        medicine = validated_data['medicine']
        if PharmacyInventoryItem.objects.filter(pharmacy=pharmacy, medicine=medicine).exists():
            raise serializers.ValidationError(
                f"This pharmacy already has {medicine.get_display_name()} in inventory"
            )
        
        item = PharmacyInventoryItem.objects.create(
            pharmacy=pharmacy,
            created_by=user,
            **validated_data
        )
        return item


class PharmacyInventoryUpdateSerializer(serializers.ModelSerializer):
    """Update inventory item (price and status)"""
    
    class Meta:
        model = PharmacyInventoryItem
        fields = ('selling_price', 'reorder_level', 'status')
    
    def validate_selling_price(self, value):
        from decimal import Decimal
        if value <= Decimal('0'):
            raise serializers.ValidationError("Selling price must be greater than 0")
        return value


class PublishInventorySerializer(serializers.ModelSerializer):
    """Serializer for publishing inventory"""
    
    class Meta:
        model = PharmacyInventoryItem
        fields = ('id', 'is_published', 'published_at', 'published_by')
        read_only_fields = fields


class PublicInventorySerializer(serializers.ModelSerializer):
    """Safe public representation for Smart Medicine Finder discovery."""

    medicine_name = serializers.CharField(source='medicine.get_display_name', read_only=True)
    pharmacy_name = serializers.CharField(source='pharmacy.brand_name', read_only=True)
    city = serializers.CharField(source='pharmacy.city', read_only=True)
    state = serializers.CharField(source='pharmacy.state', read_only=True)
    latitude = serializers.FloatField(source='pharmacy.latitude', read_only=True)
    longitude = serializers.FloatField(source='pharmacy.longitude', read_only=True)
    availability = serializers.SerializerMethodField()

    class Meta:
        model = PharmacyInventoryItem
        fields = ('id', 'medicine', 'medicine_name', 'pharmacy', 'pharmacy_name',
              'city', 'state', 'latitude', 'longitude', 'selling_price',
              'availability', 'published_at')
        read_only_fields = fields

    def get_availability(self, obj):
        from .services import InventoryPublicationService
        return InventoryPublicationService.availability(obj)


# ============================================================================
# Customer Return Serializers
# ============================================================================

class CustomerReturnListSerializer(serializers.ModelSerializer):
    """List view for customer returns"""
    
    sale_number = serializers.CharField(source='sale.receipt_number', read_only=True)
    customer_name = serializers.CharField(source='sale.customer.get_display_name', read_only=True)
    medicine_name = serializers.CharField(
        source='inventory_item.medicine.get_display_name',
        read_only=True
    )
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    condition_display = serializers.CharField(source='get_condition_display', read_only=True)
    
    class Meta:
        model = CustomerReturn
        fields = (
            'id', 'sale_number', 'customer_name', 'medicine_name', 'quantity_returned',
            'internal_quantity_returned', 'unit_role', 'unit_name',
            'condition', 'condition_display', 'status', 'status_display',
            'created_at'
        )
        read_only_fields = fields

    unit_role = serializers.CharField(source='sale_item.unit_role', read_only=True)
    unit_name = serializers.CharField(source='sale_item.unit_name', read_only=True)


class CustomerReturnDetailSerializer(serializers.ModelSerializer):
    """Detailed view for a customer return"""
    
    sale_number = serializers.CharField(source='sale.receipt_number', read_only=True)
    customer_name = serializers.CharField(source='sale.customer.get_display_name', read_only=True)
    medicine_name = serializers.CharField(
        source='inventory_item.medicine.get_display_name',
        read_only=True
    )
    batch_number = serializers.CharField(source='batch.batch_number', read_only=True)
    initiated_by_name = serializers.CharField(
        source='initiated_by.get_full_name',
        read_only=True
    )
    reviewed_by_name = serializers.CharField(
        source='reviewed_by.get_full_name',
        read_only=True
    )
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    condition_display = serializers.CharField(source='get_condition_display', read_only=True)
    disposition_display = serializers.CharField(source='get_disposition_display', read_only=True)
    unit_role = serializers.CharField(source='sale_item.unit_role', read_only=True)
    unit_name = serializers.CharField(source='sale_item.unit_name', read_only=True)
    
    class Meta:
        model = CustomerReturn
        fields = (
            'id', 'sale', 'sale_number', 'customer_name', 'sale_item', 'inventory_item',
            'medicine_name', 'batch', 'batch_number', 'quantity_returned',
            'internal_quantity_returned', 'unit_role', 'unit_name',
            'condition', 'condition_display', 'reason', 'notes', 'status',
            'status_display', 'disposition', 'disposition_display',
            'initiated_by', 'initiated_by_name', 'reviewed_by', 'reviewed_by_name',
            'created_at', 'reviewed_at'
        )
        read_only_fields = (
            'id', 'sale', 'sale_item', 'inventory_item', 'batch',
            'initiated_by', 'reviewed_by', 'created_at', 'reviewed_at',
            'disposition'
        )


class CustomerReturnInitiateSerializer(serializers.Serializer):
    """Serializer for initiating a customer return"""
    
    sale_id = serializers.UUIDField()
    sale_item_id = serializers.UUIDField()
    quantity_returned = serializers.IntegerField(min_value=1)
    condition = serializers.ChoiceField(
        choices=['SELLABLE', 'DAMAGED', 'QUARANTINED']
    )
    reason = serializers.CharField(max_length=100, required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True)
    
    def validate(self, data):
        try:
            sale = Sale.objects.select_related('pharmacy', 'customer').get(id=data['sale_id'])
            sale_item = SaleItem.objects.get(id=data['sale_item_id'], sale=sale)
        except (Sale.DoesNotExist, SaleItem.DoesNotExist):
            raise serializers.ValidationError("Invalid sale or sale item")
        
        if sale.status != 'COMPLETED':
            raise serializers.ValidationError('Only completed sales can be returned.')

        returned_quantity = CustomerReturn.objects.filter(
            sale_item=sale_item,
            status__in=['PENDING_REVIEW', 'APPROVED', 'COMPLETED'],
        ).aggregate(total=Sum('quantity_returned'))['total'] or 0
        remaining_quantity = sale_item.quantity - returned_quantity
        if data['quantity_returned'] > remaining_quantity:
            raise serializers.ValidationError(
                f"Cannot return {data['quantity_returned']}; only {remaining_quantity} units remain returnable."
            )
        
        data['sale'] = sale
        data['sale_item'] = sale_item
        return data


class CustomerReturnApproveSerializer(serializers.Serializer):
    """Serializer for approving a return"""
    
    action = serializers.ChoiceField(choices=['APPROVE', 'REJECT'])
    reason = serializers.CharField(required=False, allow_blank=True)


# ============================================================================
# Inventory Hold Serializers
# ============================================================================

class InventoryHoldListSerializer(serializers.ModelSerializer):
    """List view for inventory holds"""
    
    batch_number = serializers.CharField(source='batch.batch_number', read_only=True)
    medicine_name = serializers.CharField(
        source='inventory_item.medicine.get_display_name',
        read_only=True
    )
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    
    class Meta:
        model = InventoryHold
        fields = (
            'id', 'medicine_name', 'batch_number', 'quantity',
            'reason', 'status', 'status_display', 'created_at'
        )
        read_only_fields = fields


class InventoryHoldDetailSerializer(serializers.ModelSerializer):
    """Detailed view for an inventory hold"""
    
    batch_number = serializers.CharField(source='batch.batch_number', read_only=True)
    medicine_name = serializers.CharField(
        source='inventory_item.medicine.get_display_name',
        read_only=True
    )
    initiated_by_name = serializers.CharField(
        source='initiated_by.get_full_name',
        read_only=True
    )
    resolved_by_name = serializers.CharField(
        source='resolved_by.get_full_name',
        read_only=True
    )
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    resolution_display = serializers.CharField(source='get_resolution_display', read_only=True)
    
    class Meta:
        model = InventoryHold
        fields = (
            'id', 'batch', 'batch_number', 'inventory_item', 'medicine_name',
            'quantity', 'reason', 'notes', 'status', 'status_display',
            'resolution', 'resolution_display', 'initiated_by', 'initiated_by_name',
            'resolved_by', 'resolved_by_name', 'created_at', 'resolved_at',
            'reference_type', 'reference_id'
        )
        read_only_fields = (
            'id', 'batch', 'inventory_item', 'initiated_by', 'resolved_by',
            'created_at', 'resolved_at', 'reference_type', 'reference_id'
        )


class InventoryHoldResolveSerializer(serializers.Serializer):
    """Serializer for resolving an inventory hold"""
    
    resolution = serializers.ChoiceField(
        choices=['RETURN_TO_STOCK', 'MARK_DAMAGED', 'MARK_EXPIRED', 'WRITE_OFF', 'OTHER']
    )
    quantity = serializers.IntegerField(min_value=1)
    notes = serializers.CharField(required=False, allow_blank=True)


# ============================================================================
# Stock Adjustment Serializers
# ============================================================================

class StockAdjustmentSerializer(serializers.Serializer):
    """Serializer for stock adjustments"""
    
    inventory_item_id = serializers.UUIDField()
    batch_id = serializers.UUIDField()
    quantity_delta = serializers.IntegerField()  # Can be positive or negative
    reason = serializers.CharField(max_length=50)
    notes = serializers.CharField(required=False, allow_blank=True)
    
    def validate_reason(self, value):
        valid_reasons = [
            'STOCK_COUNT_CORRECTION', 'DATA_ENTRY_ERROR', 'FOUND',
            'ADJUSTMENT_OTHER', 'OTHER'
        ]
        if value not in valid_reasons:
            raise serializers.ValidationError(f"Invalid reason: {value}")
        return value
    
    def validate(self, data):
        if data['quantity_delta'] == 0:
            raise serializers.ValidationError("Quantity delta must not be zero")
        
        try:
            item = PharmacyInventoryItem.objects.get(id=data['inventory_item_id'])
            batch = InventoryBatch.objects.get(id=data['batch_id'], inventory_item=item)
        except (PharmacyInventoryItem.DoesNotExist, InventoryBatch.DoesNotExist):
            raise serializers.ValidationError("Invalid inventory item or batch")
        
        data['inventory_item'] = item
        data['batch'] = batch
        return data


class DamageRecordSerializer(serializers.Serializer):
    """Serializer for recording damage"""
    
    inventory_item_id = serializers.UUIDField()
    batch_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(max_length=50)
    notes = serializers.CharField(required=False, allow_blank=True)
    
    def validate_reason(self, value):
        valid_reasons = [
            'DAMAGED_IN_STORAGE', 'DAMAGED_IN_DELIVERY', 'QUALITY_ISSUE',
            'PACKAGING_COMPROMISED', 'DAMAGE_OTHER'
        ]
        if value not in valid_reasons:
            raise serializers.ValidationError(f"Invalid reason: {value}")
        return value
    
    def validate(self, data):
        try:
            item = PharmacyInventoryItem.objects.get(id=data['inventory_item_id'])
            batch = InventoryBatch.objects.get(id=data['batch_id'], inventory_item=item)
        except (PharmacyInventoryItem.DoesNotExist, InventoryBatch.DoesNotExist):
            raise serializers.ValidationError("Invalid inventory item or batch")
        
        data['inventory_item'] = item
        data['batch'] = batch
        return data


class ExpiryRecordSerializer(serializers.Serializer):
    """Serializer for recording expiry"""
    
    inventory_item_id = serializers.UUIDField()
    batch_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(max_length=50)
    notes = serializers.CharField(required=False, allow_blank=True)
    
    def validate_reason(self, value):
        valid_reasons = ['NATURAL_EXPIRY', 'RECALLED', 'DAMAGED_EXPIRY']
        if value not in valid_reasons:
            raise serializers.ValidationError(f"Invalid reason: {value}")
        return value
    
    def validate(self, data):
        try:
            item = PharmacyInventoryItem.objects.get(id=data['inventory_item_id'])
            batch = InventoryBatch.objects.get(id=data['batch_id'], inventory_item=item)
        except (PharmacyInventoryItem.DoesNotExist, InventoryBatch.DoesNotExist):
            raise serializers.ValidationError("Invalid inventory item or batch")
        
        if batch.expiry_date > timezone.now().date():
            raise serializers.ValidationError("Batch is not expired yet")
        
        data['inventory_item'] = item
        data['batch'] = batch
        return data


class LossRecordSerializer(serializers.Serializer):
    """Serializer for recording loss"""
    
    inventory_item_id = serializers.UUIDField()
    batch_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(max_length=50)
    notes = serializers.CharField(required=False, allow_blank=True)
    
    def validate_reason(self, value):
        valid_reasons = ['MISSING_INVENTORY', 'SUSPECTED_THEFT', 'UNKNOWN_LOSS']
        if value not in valid_reasons:
            raise serializers.ValidationError(f"Invalid reason: {value}")
        return value
    
    def validate(self, data):
        try:
            item = PharmacyInventoryItem.objects.get(id=data['inventory_item_id'])
            batch = InventoryBatch.objects.get(id=data['batch_id'], inventory_item=item)
        except (PharmacyInventoryItem.DoesNotExist, InventoryBatch.DoesNotExist):
            raise serializers.ValidationError("Invalid inventory item or batch")
        
        data['inventory_item'] = item
        data['batch'] = batch
        return data


# ============================================================================
# Stock Reconciliation Serializers
# ============================================================================

class StockReconciliationListSerializer(serializers.ModelSerializer):
    """List view for stock reconciliations"""
    
    batch_number = serializers.CharField(source='batch.batch_number', read_only=True)
    medicine_name = serializers.CharField(
        source='inventory_item.medicine.get_display_name',
        read_only=True
    )
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    
    class Meta:
        model = StockReconciliation
        fields = (
            'id', 'batch_number', 'medicine_name', 'expected_quantity',
            'counted_quantity', 'difference', 'status', 'status_display',
            'created_at'
        )
        read_only_fields = fields


class StockReconciliationDetailSerializer(serializers.ModelSerializer):
    """Detailed view for a stock reconciliation"""
    
    batch_number = serializers.CharField(source='batch.batch_number', read_only=True)
    medicine_name = serializers.CharField(
        source='inventory_item.medicine.get_display_name',
        read_only=True
    )
    counted_by_name = serializers.CharField(
        source='counted_by.get_full_name',
        read_only=True
    )
    approved_by_name = serializers.CharField(
        source='approved_by.get_full_name',
        read_only=True
    )
    reconciled_by_name = serializers.CharField(
        source='reconciled_by.get_full_name',
        read_only=True
    )
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    discrepancy_type_display = serializers.CharField(
        source='get_discrepancy_type_display',
        read_only=True
    )
    
    class Meta:
        model = StockReconciliation
        fields = (
            'id', 'pharmacy', 'inventory_item', 'batch', 'batch_number',
            'medicine_name', 'expected_quantity', 'expected_quantity_captured_at',
            'counted_quantity', 'counted_at', 'counted_by', 'counted_by_name',
            'difference', 'discrepancy_type', 'discrepancy_type_display',
            'reason_for_discrepancy', 'notes', 'status', 'status_display',
            'approved_by', 'approved_by_name', 'approved_at', 'approval_notes',
            'reconciled_by', 'reconciled_by_name', 'reconciled_at',
            'resulting_movement_id', 'created_at'
        )
        read_only_fields = (
            'id', 'pharmacy', 'inventory_item', 'batch', 'expected_quantity',
            'expected_quantity_captured_at', 'counted_by', 'difference',
            'discrepancy_type', 'approved_by', 'reconciled_by',
            'created_at', 'counted_at', 'approved_at', 'reconciled_at',
            'resulting_movement_id'
        )


class StockReconciliationStartSerializer(serializers.Serializer):
    """Serializer for starting a count"""
    
    inventory_item_id = serializers.UUIDField()
    batch_id = serializers.UUIDField()
    
    def validate(self, data):
        try:
            item = PharmacyInventoryItem.objects.get(id=data['inventory_item_id'])
            batch = InventoryBatch.objects.get(id=data['batch_id'], inventory_item=item)
        except (PharmacyInventoryItem.DoesNotExist, InventoryBatch.DoesNotExist):
            raise serializers.ValidationError("Invalid inventory item or batch")
        
        data['inventory_item'] = item
        data['batch'] = batch
        return data


class StockReconciliationCountSerializer(serializers.Serializer):
    """Serializer for submitting a count"""
    
    counted_quantity = serializers.IntegerField(min_value=0)


class StockReconciliationApproveSerializer(serializers.Serializer):
    """Serializer for approving a count"""
    
    approval_notes = serializers.CharField(required=False, allow_blank=True)
