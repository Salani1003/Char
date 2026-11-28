import django_filters
from django.utils import timezone

from cash.models import CashMovement, CashSession

__all__ = ['CashSessionFilter', 'CashMovementFilter']


class CashSessionFilter(django_filters.FilterSet):
    """
    Filtros de turnos: `status` (`open`, `closed`), `stale` (abiertos de un día anterior: hay que cerrarlos),
    `opened_by` (sólo útil con `cash.view_all_cashsession`; si no, ya se ve únicamente lo propio) y rango de
    fechas de apertura `date_from` / `date_to` (inclusivos, hora local).
    """

    status = django_filters.ChoiceFilter(choices=[('open', 'Abierto'), ('closed', 'Cerrado')], method='filter_status')
    stale = django_filters.BooleanFilter(method='filter_stale')
    date_from = django_filters.DateFilter(field_name='opened_at', lookup_expr='date__gte')
    date_to = django_filters.DateFilter(field_name='opened_at', lookup_expr='date__lte')

    class Meta:
        model = CashSession
        fields = ['status', 'stale', 'opened_by', 'date_from', 'date_to']

    def filter_status(self, queryset, name, value):
        return queryset.filter(closed_at__isnull=(value == 'open'))

    def filter_stale(self, queryset, name, value):
        stale = {'closed_at__isnull': True, 'opened_at__date__lt': timezone.localdate()}
        return queryset.filter(**stale) if value else queryset.exclude(**stale)


class CashMovementFilter(django_filters.FilterSet):
    """Filtros de movimientos: `session`, `kind`, `reason`, `created_by` y fechas `date_from` / `date_to` (hora local)."""

    kind = django_filters.ChoiceFilter(choices=CashMovement.KIND_CHOICES)
    reason = django_filters.ChoiceFilter(choices=CashMovement.REASON_CHOICES)
    date_from = django_filters.DateFilter(field_name='created_at', lookup_expr='date__gte')
    date_to = django_filters.DateFilter(field_name='created_at', lookup_expr='date__lte')

    class Meta:
        model = CashMovement
        fields = ['session', 'kind', 'reason', 'created_by', 'date_from', 'date_to']
