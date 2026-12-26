"""Views for the global medicine catalog and legacy pharmacy-compatible routes."""

from rest_framework import viewsets, status, permissions, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.decorators import action
from rest_framework.response import Response
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404

from pharmacy.models import PharmacyBrand, PharmacyMembership
from pharmacy.pagination import StandardResultsSetPagination
from .models import Medicine, MedicinePackaging, MedicinePackagingGTINSubmission
from .serializers import (
    AdminMedicineSerializer,
    MedicineCreateSerializer,
    MedicineDetailSerializer,
    MedicineListSerializer,
    MedicineSearchSerializer,
    MedicineUpdateSerializer,
    MedicinePackagingSerializer,
    MedicinePackagingGTINSubmissionCreateSerializer,
    MedicinePackagingGTINSubmissionSerializer,
    GTINSubmissionReviewSerializer,
    GTINSubmissionBlockSerializer,
    PharmacyMedicineSerializer,
)
from .permissions import (
    CanCreateAdminMedicine,
    CanCreateMedicine,
    CanManageMedicinePackaging,
    CanSubmitMedicinePackagingGTIN,
    CanViewMedicinePackagingGTINSubmissions,
    CanViewMedicine,
)

ADMIN_ROLES = {'SUPER_ADMIN', 'PLATFORM_ADMIN'}
PHARMACY_CREATE_ROLES = {'PHARMACY_OWNER', 'PHARMACY_MANAGER'}


class PlatformMedicineViewSet(viewsets.ModelViewSet):
    """Admin-only global medicine catalog for platform administrators."""

    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardResultsSetPagination
    queryset = Medicine.objects.select_related('created_by', 'created_by_pharmacy')

    def get_queryset(self):
        if self.request.user.role not in ADMIN_ROLES:
            return Medicine.objects.none()

        queryset = Medicine.objects.select_related('created_by', 'created_by_pharmacy')
        search = self.request.query_params.get('search', '').strip()
        if search:
            queryset = queryset.filter(
                Q(generic_name__icontains=search)
                | Q(brand_name__icontains=search)
                | Q(strength__icontains=search)
                | Q(manufacturer__icontains=search)
                | Q(nafdac_registration__icontains=search)
            )
        return queryset.order_by('generic_name', 'strength')

    def get_serializer_class(self):
        if self.action in ('update', 'partial_update'):
            return MedicineUpdateSerializer
        return AdminMedicineSerializer

    def get_permissions(self):
        if self.action in ('create', 'update', 'partial_update', 'destroy'):
            return [permissions.IsAuthenticated(), CanCreateAdminMedicine()]
        return [permissions.IsAuthenticated(), CanViewMedicine()]

    def create(self, request, *args, **kwargs):
        serializer = MedicineCreateSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        medicine = serializer.save()
        response_serializer = AdminMedicineSerializer(medicine, context={'request': request})
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)


class PharmacyMedicineViewSet(viewsets.ModelViewSet):
    """Compatibility view for pharmacy-side medicine search and creation.

    This keeps the legacy pharmacy routes working while treating medicine as a
    global catalog record instead of a pharmacy-owned entity.
    """

    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardResultsSetPagination
    queryset = Medicine.objects.all()

    def get_pharmacy(self):
        pharmacy_id = self.kwargs.get('pharmacy_id')
        if not pharmacy_id:
            return None
        return get_object_or_404(PharmacyBrand, id=pharmacy_id)

    def user_has_access_to_pharmacy(self, pharmacy):
        if pharmacy is None:
            return False

        user = self.request.user
        if user.role in ADMIN_ROLES:
            return True
        if user.role == 'PHARMACY_OWNER':
            return pharmacy.owner_id == user.id
        if user.role == 'PHARMACY_MANAGER':
            return PharmacyMembership.objects.filter(
                user=user,
                pharmacy=pharmacy,
                status='APPROVED',
            ).exists()
        return False

    def resolve_created_by_pharmacy(self):
        user = self.request.user
        if user.role in ADMIN_ROLES:
            return None

        pharmacy_id = self.kwargs.get('pharmacy_id') or self.request.query_params.get('pharmacy_id')
        pharmacy = get_object_or_404(PharmacyBrand, id=pharmacy_id) if pharmacy_id else None
        if pharmacy is not None and self.user_has_access_to_pharmacy(pharmacy):
            return pharmacy
        if user.role == 'PHARMACY_OWNER' and getattr(user, 'owned_pharmacy_brand', None):
            return user.owned_pharmacy_brand

        memberships = PharmacyMembership.objects.filter(
            user=user,
            status='APPROVED',
        ).select_related('pharmacy').order_by('pharmacy__brand_name')
        if memberships.count() == 1:
            return memberships.first().pharmacy
        return None

    def get_queryset(self):
        queryset = Medicine.objects.all()
        if self.action == 'retrieve' and self.request.user.role in ADMIN_ROLES:
            queryset = queryset.select_related('created_by', 'created_by_pharmacy')
        search = self.request.query_params.get('search', '').strip() or self.request.query_params.get('q', '').strip()
        if search:
            search_filter = (
                Q(generic_name__icontains=search)
                | Q(brand_name__icontains=search)
                | Q(strength__icontains=search)
                | Q(manufacturer__icontains=search)
                | Q(dosage_form__icontains=search)
                | Q(route__icontains=search)
                | Q(pack_size_unit__icontains=search)
                | Q(description__icontains=search)
                | Q(nafdac_registration__icontains=search)
                | Q(source_product_id__icontains=search)
            )
            if search.isdecimal():
                search_filter |= Q(pack_size=int(search))
            queryset = queryset.filter(search_filter)
        return queryset.order_by('generic_name', 'strength')

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.action == 'create':
            context['created_by_pharmacy'] = self.resolve_created_by_pharmacy()
            context['source'] = 'PHARMACY' if context['created_by_pharmacy'] else None
        return context

    def get_serializer_class(self):
        if self.action == 'create':
            return MedicineCreateSerializer
        if self.action == 'retrieve':
            return AdminMedicineSerializer if self.request.user.role in ADMIN_ROLES else PharmacyMedicineSerializer
        return MedicineListSerializer

    def get_permissions(self):
        if self.action in ('create', 'update', 'partial_update', 'destroy'):
            return [permissions.IsAuthenticated(), CanCreateMedicine()]
        return [permissions.IsAuthenticated(), CanViewMedicine()]

    def create(self, request, *args, **kwargs):
        if request.user.role in ADMIN_ROLES:
            return Response({'detail': 'Use the admin medicine endpoint to create a catalog record as an administrator.'}, status=status.HTTP_403_FORBIDDEN)

        pharmacy = self.resolve_created_by_pharmacy()
        if not pharmacy:
            return Response({'detail': 'A valid pharmacy context with approved access is required. Provide pharmacy_id when you belong to multiple pharmacies.'}, status=status.HTTP_403_FORBIDDEN)
        if not self.user_has_access_to_pharmacy(pharmacy):
            return Response({'detail': 'You do not have access to this pharmacy.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = self.get_serializer(data=request.data, context={'request': request, 'created_by_pharmacy': pharmacy})
        serializer.is_valid(raise_exception=True)
        medicine = serializer.save()
        response_serializer = PharmacyMedicineSerializer(medicine, context={'request': request})
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'])
    def search(self, request, **kwargs):
        search_term = request.query_params.get('q', '').strip() or request.query_params.get('search', '').strip()
        if not search_term or len(search_term) < 2:
            return Response({'detail': 'Search term must be at least 2 characters'}, status=status.HTTP_400_BAD_REQUEST)

        limit_param = request.query_params.get('limit', '20')
        try:
            limit = min(max(int(limit_param), 1), 50)
        except (TypeError, ValueError):
            limit = 20

        medicines = self.get_queryset()[:limit]
        serializer = MedicineSearchSerializer(medicines, many=True)
        return Response(serializer.data)


class MedicinePackagingViewSet(viewsets.ModelViewSet):
    """Authenticated management and GTIN lookup for global medicine packaging."""

    queryset = MedicinePackaging.objects.select_related('medicine')
    serializer_class = MedicinePackagingSerializer
    pagination_class = StandardResultsSetPagination

    def get_permissions(self):
        if self.action in ('create', 'update', 'partial_update', 'activate', 'deactivate'):
            return [permissions.IsAuthenticated(), CanManageMedicinePackaging()]
        return [permissions.IsAuthenticated(), CanViewMedicine()]

    def get_queryset(self):
        queryset = super().get_queryset()
        medicine_id = self.request.query_params.get('medicine_id')
        if medicine_id:
            queryset = queryset.filter(medicine_id=medicine_id)
        return queryset

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.check_object_permissions(request, serializer.validated_data['medicine'])
        packaging = serializer.save()
        return Response(
            self.get_serializer(packaging).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=False, methods=('get',))
    def lookup(self, request):
        submitted_gtin = request.query_params.get('gtin', '')
        gtin = MedicinePackaging.normalize_gtin(submitted_gtin)
        if not MedicinePackaging.is_valid_gtin(gtin):
            raise serializers.ValidationError({
                'gtin': 'Enter a valid GTIN-8, GTIN-12, GTIN-13, or GTIN-14 including its check digit.'
            })

        packaging = get_object_or_404(
            MedicinePackaging.objects.select_related('medicine'),
            gtin=gtin,
            is_active=True,
        )
        return Response(self.get_serializer(packaging).data)

    @action(detail=True, methods=('post',))
    def activate(self, request, pk=None):
        packaging = self.get_object()
        packaging.is_active = True
        packaging.save()
        return Response(self.get_serializer(packaging).data)

    @action(detail=True, methods=('post',))
    def deactivate(self, request, pk=None):
        packaging = self.get_object()
        packaging.is_active = False
        packaging.save()
        return Response(self.get_serializer(packaging).data)


class MedicinePackagingGTINSubmissionViewSet(viewsets.ModelViewSet):
    """Pharmacy GTIN submissions and platform-admin review."""

    queryset = MedicinePackagingGTINSubmission.objects.select_related(
        'medicine',
        'pharmacy',
        'submitted_by',
        'reviewed_by',
        'resulting_packaging',
    )
    serializer_class = MedicinePackagingGTINSubmissionSerializer

    def get_permissions(self):
        if self.action == 'create':
            return [permissions.IsAuthenticated(), CanSubmitMedicinePackagingGTIN()]
        if self.action == 'list':
            return [
                permissions.IsAuthenticated(),
                CanViewMedicinePackagingGTINSubmissions(),
            ]
        return [permissions.IsAuthenticated(), CanManageMedicinePackaging()]

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.user.role in ADMIN_ROLES:
            pass
        elif self.action == 'list':
            pharmacy = self._resolve_submission_pharmacy(self.request)
            queryset = queryset.filter(
                pharmacy=pharmacy,
                submitted_by=self.request.user,
            )
        else:
            return queryset.none()

        submission_status = self.request.query_params.get('status', '').strip().upper()
        if submission_status:
            allowed_statuses = {
                status for status, _ in MedicinePackagingGTINSubmission.STATUS_CHOICES
            }
            if submission_status not in allowed_statuses:
                raise serializers.ValidationError({
                    'status': 'Choose PENDING, APPROVED, or REJECTED.'
                })
            queryset = queryset.filter(status=submission_status)
        return queryset

    def create(self, request, *args, **kwargs):
        pharmacy = self._resolve_submission_pharmacy(request)
        payload = request.data.copy()
        payload.pop('pharmacy_id', None)
        serializer = MedicinePackagingGTINSubmissionCreateSerializer(data=payload)
        serializer.is_valid(raise_exception=True)

        medicine = serializer.validated_data['medicine']
        gtin = serializer.validated_data['gtin']
        existing_packaging = MedicinePackaging.objects.select_related('medicine').filter(
            gtin=gtin,
        ).first()
        if existing_packaging is not None:
            if existing_packaging.medicine_id != medicine.pk:
                return Response(
                    {'gtin': 'This GTIN is already associated with a different medicine.'},
                    status=status.HTTP_409_CONFLICT,
                )
            return Response({
                'result': 'existing_packaging',
                'packaging': MedicinePackagingSerializer(existing_packaging).data,
            }, status=status.HTTP_200_OK)

        private_conflict = MedicinePackagingGTINSubmission.objects.filter(
            gtin=gtin,
        ).exclude(medicine_id=medicine.pk).exclude(pharmacy=pharmacy).first()
        if private_conflict is not None:
            return Response(
                {'gtin': 'This GTIN cannot be associated with a different medicine.'},
                status=status.HTTP_409_CONFLICT,
            )

        try:
            with transaction.atomic():
                submission, created = MedicinePackagingGTINSubmission.objects.get_or_create(
                    pharmacy=pharmacy,
                    gtin=gtin,
                    defaults={
                        'medicine': medicine,
                        'packaging_description': serializer.validated_data[
                            'packaging_description'
                        ],
                        'intended_unit_role': serializer.validated_data[
                            'intended_unit_role'
                        ],
                        'pharmacy': pharmacy,
                        'submitted_by': request.user,
                    },
                )
        except IntegrityError:
            existing_packaging = MedicinePackaging.objects.filter(gtin=gtin).first()
            if existing_packaging is not None:
                if existing_packaging.medicine_id != medicine.pk:
                    return Response(
                        {'gtin': 'This GTIN is already associated with a different medicine.'},
                        status=status.HTTP_409_CONFLICT,
                    )
                return Response({
                    'result': 'existing_packaging',
                    'packaging': MedicinePackagingSerializer(existing_packaging).data,
                }, status=status.HTTP_200_OK)
            submission = get_object_or_404(
                MedicinePackagingGTINSubmission.objects,
                pharmacy=pharmacy,
                gtin=gtin,
            )
            created = False

        if submission.medicine_id != medicine.pk:
            return Response(
                {'gtin': 'This GTIN already has a contribution for a different medicine.'},
                status=status.HTTP_409_CONFLICT,
            )
        return Response({
            'result': 'submitted' if created else 'existing_submission',
            'submission_id': str(submission.pk),
            'medicine_id': str(submission.medicine_id),
            'gtin': submission.gtin,
            'packaging_description': submission.packaging_description,
            'unit_role': submission.intended_unit_role,
            'status': submission.status,
            'private_available': submission.local_use_status == 'ACTIVE',
            'local_use_status': submission.local_use_status,
        }, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=True, methods=('post',))
    def approve(self, request, pk=None):
        submission = self.get_object()
        serializer = GTINSubmissionReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            packaging = submission.approve(request.user)
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            return Response({'detail': detail}, status=status.HTTP_409_CONFLICT)
        return Response({
            'submission': self.get_serializer(submission).data,
            'packaging': MedicinePackagingSerializer(packaging).data,
        })

    @action(detail=True, methods=('post',))
    def reject(self, request, pk=None):
        submission = self.get_object()
        serializer = GTINSubmissionReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            submission.reject(
                request.user,
                serializer.validated_data.get('review_note', ''),
            )
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            return Response({'detail': detail}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(submission).data)

    @action(detail=True, methods=('post',))
    def block_local_use(self, request, pk=None):
        submission = self.get_object()
        serializer = GTINSubmissionBlockSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            submission.block_local_use(
                request.user,
                serializer.validated_data['blocked_reason'],
            )
        except DjangoValidationError as error:
            detail = error.message_dict if hasattr(error, 'message_dict') else error.messages
            return Response({'detail': detail}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(submission).data)

    @staticmethod
    def _resolve_submission_pharmacy(request):
        user = request.user
        pharmacy_id = request.data.get('pharmacy_id') or request.query_params.get('pharmacy_id')
        if pharmacy_id:
            try:
                pharmacy_id = PharmacyBrand._meta.pk.to_python(pharmacy_id)
            except (DjangoValidationError, TypeError, ValueError) as error:
                raise serializers.ValidationError({
                    'pharmacy_id': 'Enter a valid pharmacy identifier.'
                }) from error
        if user.role == 'PHARMACY_OWNER':
            pharmacy = getattr(user, 'owned_pharmacy_brand', None)
            if pharmacy is None:
                raise PermissionDenied('You do not own a pharmacy.')
            if pharmacy_id and pharmacy.pk != pharmacy_id:
                raise PermissionDenied('You are not authorized for this pharmacy.')
            return pharmacy

        memberships = PharmacyMembership.objects.filter(
            user=user,
            status='APPROVED',
        ).select_related('pharmacy')
        if pharmacy_id:
            membership = memberships.filter(pharmacy_id=pharmacy_id).first()
            if membership is None:
                raise PermissionDenied('You are not authorized for this pharmacy.')
            return membership.pharmacy

        count = memberships.count()
        if count == 0:
            raise PermissionDenied('You do not have an approved pharmacy membership.')
        if count > 1:
            raise serializers.ValidationError({
                'pharmacy_id': (
                    'Select a pharmacy_id because you have access to multiple pharmacies.'
                )
            })
        return memberships.get().pharmacy
