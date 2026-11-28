from rest_framework.routers import DefaultRouter

from cash.views import CashMovementViewSet, CashSessionViewSet, CashSummaryViewSet

router = DefaultRouter()
router.register('cash/summary', CashSummaryViewSet, basename='cash-summary')
router.register('cash-sessions', CashSessionViewSet, basename='cash-session')
router.register('cash-movements', CashMovementViewSet, basename='cash-movement')

urlpatterns = router.urls
