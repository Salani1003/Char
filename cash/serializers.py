from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers

from cash.models import CashMovement, CashSession
from cash.reports import session_breakdown
from sales.models import Exchange, Sale

__all__ = [
    'CashSummaryQuerySerializer', 'CashSummarySerializer', 'CashSessionSerializer', 'CashSessionDetailSerializer',
    'CashSessionOpenSerializer', 'CashSessionCloseSerializer', 'CashMovementSerializer', 'CashMovementCreateSerializer',
    'MethodRowSerializer', 'TotalsSerializer',
]

MAX_RANGE_DAYS = 366


class CashSummaryQuerySerializer(serializers.Serializer):
    """
    Parámetros del resumen. Sin fechas, es hoy; las dos van juntas (o ninguna) y son el rango inclusivo
    (hora de Buenos Aires, máximo un año).
    """

    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    created_by = serializers.IntegerField(required=False, min_value=1)

    def validate(self, attrs):
        date_from, date_to = attrs.get('date_from'), attrs.get('date_to')
        if date_from is None and date_to is None:
            date_from = date_to = timezone.localdate()
        elif date_from is None or date_to is None:
            missing = 'date_from' if date_from is None else 'date_to'
            raise serializers.ValidationError({
                missing: 'Para filtrar por fechas es necesario enviar ambas: fecha desde (date_from) y fecha hasta (date_to).',
            })
        if date_from > date_to:
            raise serializers.ValidationError({'date_from': 'No puede ser posterior a `date_to`.'})
        if date_to - date_from > timedelta(days=MAX_RANGE_DAYS - 1):
            raise serializers.ValidationError({'date_to': f'El rango máximo es de {MAX_RANGE_DAYS} días.'})
        attrs['date_from'], attrs['date_to'] = date_from, date_to
        return attrs


def _money():
    return serializers.DecimalField(max_digits=14, decimal_places=2)


class MethodRowSerializer(serializers.Serializer):
    payment_method = serializers.CharField()
    payment_method_display = serializers.CharField()
    sales_total = _money()
    sales_count = serializers.IntegerField()
    exchanges_total = _money()
    exchanges_count = serializers.IntegerField()
    voids_total = _money()
    voids_count = serializers.IntegerField()
    net = _money()


class TotalsSerializer(serializers.Serializer):
    sales_total = _money()
    sales_count = serializers.IntegerField()
    exchanges_total = _money()
    exchanges_count = serializers.IntegerField()
    voids_total = _money()
    voids_count = serializers.IntegerField()
    net = _money()
    discounts_given = _money()


class CashSummarySerializer(serializers.Serializer):
    date_from = serializers.DateField()
    date_to = serializers.DateField()
    created_by = serializers.IntegerField(allow_null=True)
    by_payment_method = MethodRowSerializer(many=True)
    totals = TotalsSerializer()


class _SessionTotalsSerializer(serializers.Serializer):
    sales_total = _money()
    sales_count = serializers.IntegerField()
    exchanges_total = _money()
    exchanges_count = serializers.IntegerField()
    voids_total = _money()
    voids_count = serializers.IntegerField()
    net = _money()


class CashSessionSerializer(serializers.ModelSerializer):
    """Fila del listado de turnos. `expected_cash` está siempre: en vivo con el turno abierto, congelado al cerrar."""

    opened_by_email = serializers.CharField(source='opened_by.email', read_only=True)
    closed_by_email = serializers.CharField(source='closed_by.email', read_only=True, default=None)
    status = serializers.SerializerMethodField(help_text='`open` o `closed`.')
    is_stale = serializers.BooleanField(read_only=True, help_text='Abierto de un día anterior: hay que cerrarlo para operar.')
    expected_cash = serializers.SerializerMethodField(help_text='Efectivo que debería haber (en vivo si está abierto).')

    class Meta:
        model = CashSession
        fields = [
            'id', 'opened_by', 'opened_by_email', 'opened_at', 'opening_cash', 'suggested_opening_cash', 'status',
            'is_stale', 'closed_at', 'closed_recorded_at', 'closed_by', 'closed_by_email', 'counted_cash',
            'expected_cash', 'difference', 'note',
        ]
        read_only_fields = fields

    def get_status(self, obj) -> str:
        return 'open' if obj.is_open else 'closed'

    def _breakdown(self, obj):
        if not hasattr(obj, '_breakdown_cache'):
            obj._breakdown_cache = session_breakdown(obj)
        return obj._breakdown_cache

    def get_expected_cash(self, obj) -> str:
        value = obj.expected_cash if not obj.is_open else self._breakdown(obj)['expected_cash']
        return f'{value:.2f}'


class _SessionSaleSerializer(serializers.ModelSerializer):
    created_by_email = serializers.CharField(source='created_by.email', read_only=True, default=None)

    class Meta:
        model = Sale
        fields = ['id', 'total', 'payment_method', 'status', 'created_at', 'created_by', 'created_by_email']
        read_only_fields = fields


class _SessionExchangeSerializer(serializers.ModelSerializer):
    created_by_email = serializers.CharField(source='created_by.email', read_only=True, default=None)

    class Meta:
        model = Exchange
        fields = ['id', 'sale', 'difference', 'payment_method', 'status', 'created_at', 'created_by', 'created_by_email']
        read_only_fields = fields


class CashMovementSerializer(serializers.ModelSerializer):
    kind_display = serializers.CharField(source='get_kind_display', read_only=True)
    reason_display = serializers.CharField(source='get_reason_display', read_only=True)
    created_by_email = serializers.CharField(source='created_by.email', read_only=True, default=None)

    class Meta:
        model = CashMovement
        fields = [
            'id', 'session', 'kind', 'kind_display', 'reason', 'reason_display', 'amount', 'note', 'created_at',
            'created_by', 'created_by_email',
        ]
        read_only_fields = fields


class _VoidLineSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=['sale', 'exchange'])
    id = serializers.IntegerField()
    amount = _money()
    payment_method = serializers.CharField()
    voided_at = serializers.DateTimeField()
    void_reason = serializers.CharField()


class CashSessionDetailSerializer(CashSessionSerializer):
    """
    Turno con lo que pasó en él: totales por medio de pago, las ventas y cambios que se registraron, las anulaciones
    que restaron de su efectivo (`voids`: de algo de un turno ya cerrado) y, con `cash.view_cashmovement`, sus movimientos.
    """

    by_payment_method = serializers.SerializerMethodField()
    totals = serializers.SerializerMethodField()
    movements_in = serializers.SerializerMethodField()
    movements_out = serializers.SerializerMethodField()
    sales = serializers.SerializerMethodField()
    exchanges = serializers.SerializerMethodField()
    voids = serializers.SerializerMethodField()
    movements = serializers.SerializerMethodField()

    class Meta(CashSessionSerializer.Meta):
        fields = CashSessionSerializer.Meta.fields + [
            'by_payment_method', 'totals', 'movements_in', 'movements_out', 'sales', 'exchanges', 'voids', 'movements',
        ]
        read_only_fields = fields

    def get_by_payment_method(self, obj) -> list[dict]:
        return MethodRowSerializer(self._breakdown(obj)['by_payment_method'], many=True).data

    def get_totals(self, obj) -> dict:
        return _SessionTotalsSerializer(self._breakdown(obj)['totals']).data

    def get_movements_in(self, obj) -> str:
        return f"{self._breakdown(obj)['movements_in']:.2f}"

    def get_movements_out(self, obj) -> str:
        return f"{self._breakdown(obj)['movements_out']:.2f}"

    def get_sales(self, obj) -> list[dict]:
        sales = Sale.objects.filter(cash_session=obj).select_related('created_by').order_by('id')
        return _SessionSaleSerializer(sales, many=True).data

    def get_exchanges(self, obj) -> list[dict]:
        exchanges = Exchange.objects.filter(cash_session=obj).select_related('created_by').order_by('id')
        return _SessionExchangeSerializer(exchanges, many=True).data

    def get_voids(self, obj) -> list[dict]:
        lines = [
            {'type': 'sale', 'id': sale.pk, 'amount': sale.total, 'payment_method': sale.payment_method,
             'voided_at': sale.voided_at, 'void_reason': sale.void_reason}
            for sale in Sale.objects.filter(void_cash_session=obj).order_by('voided_at')
        ] + [
            {'type': 'exchange', 'id': exchange.pk, 'amount': exchange.difference, 'payment_method': exchange.payment_method,
             'voided_at': exchange.voided_at, 'void_reason': exchange.void_reason}
            for exchange in Exchange.objects.filter(void_cash_session=obj).order_by('voided_at')
        ]
        return _VoidLineSerializer(sorted(lines, key=lambda line: line['voided_at']), many=True).data

    def get_movements(self, obj) -> list[dict] | None:
        request = self.context.get('request')
        if request is None or not request.user.has_perm('cash.view_cashmovement'):
            return None
        return CashMovementSerializer(obj.movements.select_related('created_by').order_by('id'), many=True).data

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data.get('movements') is None:
            data.pop('movements', None)
        return data


class CashSessionOpenSerializer(serializers.Serializer):
    opening_cash = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=0, required=False,
        help_text='Efectivo inicial. Sin enviarlo se usa lo contado en tu último cierre (o 0).',
    )


class CashSessionCloseSerializer(serializers.Serializer):
    counted_cash = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, help_text='Efectivo contado.')
    note = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default='',
        help_text='Obligatoria si hay diferencia entre lo contado y lo esperado.',
    )


class CashMovementCreateSerializer(serializers.Serializer):
    session = serializers.PrimaryKeyRelatedField(queryset=CashSession.objects.all(), help_text='Turno abierto.')
    kind = serializers.ChoiceField(choices=CashMovement.KIND_CHOICES)
    reason = serializers.ChoiceField(choices=CashMovement.REASON_CHOICES)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'))
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')
