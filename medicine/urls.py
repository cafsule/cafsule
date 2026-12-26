from django.urls import path
from .views import (
    MedicinePackagingGTINSubmissionViewSet,
    MedicinePackagingViewSet,
    PharmacyMedicineViewSet,
    PlatformMedicineViewSet,
)

packaging_list = MedicinePackagingViewSet.as_view({'get': 'list', 'post': 'create'})
packaging_lookup = MedicinePackagingViewSet.as_view({'get': 'lookup'})
packaging_detail = MedicinePackagingViewSet.as_view({
    'get': 'retrieve',
    'put': 'update',
    'patch': 'partial_update',
})
packaging_activate = MedicinePackagingViewSet.as_view({'post': 'activate'})
packaging_deactivate = MedicinePackagingViewSet.as_view({'post': 'deactivate'})
gtin_submission_list = MedicinePackagingGTINSubmissionViewSet.as_view({
    'get': 'list',
    'post': 'create',
})
gtin_submission_detail = MedicinePackagingGTINSubmissionViewSet.as_view({
    'get': 'retrieve',
})
gtin_submission_approve = MedicinePackagingGTINSubmissionViewSet.as_view({
    'post': 'approve',
})
gtin_submission_reject = MedicinePackagingGTINSubmissionViewSet.as_view({
    'post': 'reject',
})
gtin_submission_block = MedicinePackagingGTINSubmissionViewSet.as_view({
    'post': 'block_local_use',
})

urlpatterns = [
    path('packaging/lookup/', packaging_lookup, name='medicine-packaging-lookup'),
    path('packaging/', packaging_list, name='medicine-packaging-list'),
    path('packaging/<uuid:pk>/activate/', packaging_activate, name='medicine-packaging-activate'),
    path('packaging/<uuid:pk>/deactivate/', packaging_deactivate, name='medicine-packaging-deactivate'),
    path('packaging/<uuid:pk>/', packaging_detail, name='medicine-packaging-detail'),
    path('packaging-submissions/', gtin_submission_list, name='medicine-packaging-gtin-submission-list'),
    path('packaging-submissions/<uuid:pk>/approve/', gtin_submission_approve, name='medicine-packaging-gtin-submission-approve'),
    path('packaging-submissions/<uuid:pk>/reject/', gtin_submission_reject, name='medicine-packaging-gtin-submission-reject'),
    path('packaging-submissions/<uuid:pk>/block-local-use/', gtin_submission_block, name='medicine-packaging-gtin-submission-block'),
    path('packaging-submissions/<uuid:pk>/', gtin_submission_detail, name='medicine-packaging-gtin-submission-detail'),
    path('medicines/', PharmacyMedicineViewSet.as_view({'get': 'list', 'post': 'create'}), name='global-medicines-list'),
    path('medicines/search/', PharmacyMedicineViewSet.as_view({'get': 'search'}), name='global-medicines-search'),
    path('medicines/<uuid:pk>/', PharmacyMedicineViewSet.as_view({'get': 'retrieve'}), name='global-medicines-detail'),
    path('admin/medicines/', PlatformMedicineViewSet.as_view({'get': 'list', 'post': 'create'}), name='platform-medicines-list'),
    path('admin/medicines/<uuid:pk>/', PlatformMedicineViewSet.as_view({'get': 'retrieve', 'patch': 'partial_update', 'put': 'update'}), name='platform-medicines-detail'),
]
