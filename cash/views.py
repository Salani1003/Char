from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response

from cash.filters import CashMovementFilter, CashSessionFilter
from cash.models import CashMovement, CashSession
from cash.reports import cash_summary, day_range
from cash.schemas import CASH_MOVEMENT_VIEWSET_SCHEMA, CASH_SESSION_VIEWSET_SCHEMA, CASH_SUMMARY_VIEWSET_SCHEMA
from cash.serializers import (
    CashMovementCreateSerializer,
    CashMovementSerializer,
    CashSessionCloseSerializer,
    CashSessionDetailSerializer,
    CashSessionOpenSerializer,
    CashSessionSerializer,
    CashSummaryQuerySerializer,
    CashSummarySerializer,
)
from cash.services import add_movement, close_session, get_open_session, open_session, suggested_opening_cash
from core.pagination import DefaultPagination
from core.permissions import ActionPermission


@CASH_SUMMARY_VIEWSET_SCHEMA
class CashSummaryViewSet(viewsets.ViewSet):
    """
    Resumen de caja. `sales.view_all_cash_summary` ve todo (y puede filtrar por `created_by`); con sólo
    `sales.view_cash_summary` se ve la propia caja.
    """

    permission_classes = [ActionPermission]
    required_any_perms = {'list': ['sales.view_cash_summary', 'sales.view_all_cash_summary']}

    def list(self, request):
        query = CashSummaryQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data

        created_by = params.get('created_by')
        if not request.user.has_perm('sales.view_all_cash_summary'):
            if created_by not in (None, request.user.pk):
                raise PermissionDenied('Sólo podés ver tu propia caja.')
            created_by = request.user.pk

        start, end = day_range(params['date_from'], params['date_to'])
        data = {
            'date_from': params['date_from'], 'date_to': params['date_to'], 'created_by': created_by,
            **cash_summary(start, end, created_by=created_by),
        }
        return Response(CashSummarySerializer(data).data)


@CASH_SESSION_VIEWSET_SCHEMA
class CashSessionViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """
    Turnos de caja. Cada usuario ve los suyos; con `cash.view_all_cashsession`, los de todos. Se abren, se cierran
    y se consultan: no se editan ni se borran. Permisos por acción: `cash.view_cashsession`, `cash.add_cashsession`
    (abrir) y `cash.close_cashsession` / `cash.close_any_cashsession` (cerrar el propio / el de otro).
    """

    queryset = CashSession.objects.select_related('opened_by', 'closed_by')
    permission_classes = [ActionPermission]
    required_perms = {
        'list': ['cash.view_cashsession'],
        'retrieve': ['cash.view_cashsession'],
        'current': ['cash.view_cashsession'],
        'create': ['cash.add_cashsession'],
    }
    required_any_perms = {'close': ['cash.close_cashsession', 'cash.close_any_cashsession']}
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = CashSessionFilter
    ordering_fields = ['opened_at', 'closed_at', 'id']
    ordering = ['-opened_at', '-id']

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.user.has_perm('cash.view_all_cashsession'):
            return queryset
        return queryset.filter(opened_by=self.request.user)

    def get_serializer_class(self):
        return {
            'create': CashSessionOpenSerializer, 'close': CashSessionCloseSerializer,
            'retrieve': CashSessionDetailSerializer, 'current': CashSessionDetailSerializer,
        }.get(self.action, CashSessionSerializer)

    def _detail(self, session):
        return CashSessionDetailSerializer(session, context=self.get_serializer_context()).data

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        session = open_session(request.user, opening_cash=serializer.validated_data.get('opening_cash'))
        return Response(self._detail(session), status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'])
    def current(self, request):
        session = get_open_session(request.user)
        if session is None:
            return Response({
                'detail': 'No tenés un turno abierto.', 'code': 'no_open_session',
                'suggested_opening_cash': f'{suggested_opening_cash(request.user):.2f}',
            }, status=status.HTTP_404_NOT_FOUND)
        return Response(self._detail(session))

    @action(detail=True, methods=['post'])
    def close(self, request, pk=None):
        session = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        session = close_session(session, request.user, data['counted_cash'], note=data['note'])
        return Response(self._detail(session))


@CASH_MOVEMENT_VIEWSET_SCHEMA
class CashMovementViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """
    Movimientos manuales de efectivo (retiros, gastos, depósitos, ingresos) sobre un turno abierto. Se registran y
    se consultan: no se editan ni se borran (un error se corrige con otro movimiento). Permisos:
    `cash.view_cashmovement` y `cash.add_cashmovement`.
    """

    queryset = CashMovement.objects.select_related('created_by')
    permission_classes = [ActionPermission]
    required_perms = {
        'list': ['cash.view_cashmovement'],
        'retrieve': ['cash.view_cashmovement'],
        'create': ['cash.add_cashmovement'],
    }
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = CashMovementFilter
    ordering_fields = ['created_at', 'amount', 'id']
    ordering = ['-created_at', '-id']

    def get_serializer_class(self):
        return CashMovementCreateSerializer if self.action == 'create' else CashMovementSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        movement = add_movement(
            data['session'], request.user, data['kind'], data['reason'], data['amount'], note=data['note'],
        )
        return Response(CashMovementSerializer(movement).data, status=status.HTTP_201_CREATED)
