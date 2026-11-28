"""
Resumen de caja: cuánto se cobró por medio de pago en un rango de fecha-hora.

Contabilidad por **fecha del evento**: una venta (o la diferencia a pagar de un cambio) suma el día en que se
hizo (`created_at`); anularla resta el día en que se anuló (`voided_at`). Así un día pasado no cambia nunca por
una anulación posterior. Las anulaciones de ventas/cambios de un vendedor se atribuyen a ese vendedor (el que
los registró), no a quien anula.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from cash.models import CashMovement
from sales.models import Exchange, PaymentMethod, Sale

__all__ = ['day_range', 'cash_summary', 'session_breakdown']

ZERO = Decimal('0.00')


def day_range(date_from, date_to):
    """`[inicio, fin)` aware que cubre de `date_from` a `date_to` inclusive, en hora local."""
    start = timezone.make_aware(datetime.combine(date_from, time.min))
    end = timezone.make_aware(datetime.combine(date_to + timedelta(days=1), time.min))
    return start, end


def _grouped(queryset, amount):
    """`{medio_de_pago: (suma, cantidad)}` del queryset."""
    rows = queryset.order_by().values('payment_method').annotate(total=Sum(amount), n=Count('id'))
    return {row['payment_method']: (row['total'] or ZERO, row['n']) for row in rows}


def _build_rows(sold, exchanged, voided_sales, voided_exchanges):
    """Arma las filas por medio de pago (siempre los cinco) y los totales a partir de los `_grouped`."""
    rows = []
    for method, label in PaymentMethod.choices:
        sales_total, sales_count = sold.get(method, (ZERO, 0))
        exchanges_total, exchanges_count = exchanged.get(method, (ZERO, 0))
        void_sales_total, void_sales_count = voided_sales.get(method, (ZERO, 0))
        void_exchanges_total, void_exchanges_count = voided_exchanges.get(method, (ZERO, 0))
        voids_total = -(void_sales_total + void_exchanges_total)
        rows.append({
            'payment_method': method, 'payment_method_display': label,
            'sales_total': sales_total, 'sales_count': sales_count,
            'exchanges_total': exchanges_total, 'exchanges_count': exchanges_count,
            'voids_total': voids_total, 'voids_count': void_sales_count + void_exchanges_count,
            'net': sales_total + exchanges_total + voids_total,
        })
    totals = {
        key: sum((row[key] for row in rows), ZERO if key.endswith('_total') or key == 'net' else 0)
        for key in (
            'sales_total', 'sales_count', 'exchanges_total', 'exchanges_count', 'voids_total', 'voids_count', 'net',
        )
    }
    return rows, totals


def cash_summary(start, end, created_by=None):
    """
    Resumen del rango `[start, end)` (datetimes aware; el servicio no sabe de días, así el arqueo por turno
    puede reutilizarlo). Con `created_by`, sólo lo registrado por ese usuario.

    Por medio de pago (siempre los cinco): ventas y diferencias a pagar de cambios hechas en el rango (aunque
    se hayan anulado después: se restan por separado), y lo anulado en el rango (`voids_*`, en negativo).
    `net = ventas + cambios + anulaciones`. Los cambios sólo cuentan con diferencia a pagar (> 0): sin ella no
    mueve plata. `discounts_given` suma el descuento de las ventas completadas del rango.
    """
    sales = Sale.objects.all()
    exchanges = Exchange.objects.filter(difference__gt=0)
    if created_by is not None:
        sales = sales.filter(created_by=created_by)
        exchanges = exchanges.filter(created_by=created_by)

    sold = _grouped(sales.filter(created_at__gte=start, created_at__lt=end), 'total')
    exchanged = _grouped(exchanges.filter(created_at__gte=start, created_at__lt=end), 'difference')
    voided_sales = _grouped(
        sales.filter(status=Sale.Status.ANULADA, voided_at__gte=start, voided_at__lt=end), 'total',
    )
    voided_exchanges = _grouped(
        exchanges.filter(status=Exchange.Status.ANULADA, voided_at__gte=start, voided_at__lt=end), 'difference',
    )
    discounts = sales.filter(
        status=Sale.Status.COMPLETADA, created_at__gte=start, created_at__lt=end,
    ).aggregate(v=Sum(F('subtotal') - F('total')))['v'] or ZERO

    rows, totals = _build_rows(sold, exchanged, voided_sales, voided_exchanges)
    totals['discounts_given'] = discounts
    return {'by_payment_method': rows, 'totals': totals}


def session_breakdown(session):
    """
    Lo que pasó en un turno, por medio de pago, y su efectivo esperado:

        esperado = efectivo inicial + ventas en efectivo + diferencias de cambios en efectivo
                   − anulaciones en efectivo restadas en este turno ± movimientos manuales

    Las ventas y cambios del turno cuentan si están completadas; en un turno ya cerrado también los que se anularon
    DESPUÉS del cierre (así lo mostrado coincide con el esperado congelado). Una anulación posterior de algo de un
    turno cerrado resta en el turno de quien anula (`void_cash_session`), nunca en el cerrado. Con el turno abierto
    es un cálculo en vivo; al cerrar se congela en `CashSession.expected_cash`.
    """
    live = Q(status=Sale.Status.COMPLETADA)
    if session.closed_recorded_at:
        live |= Q(voided_at__gt=session.closed_recorded_at)
    sold = _grouped(Sale.objects.filter(live, cash_session=session), 'total')
    exchanged = _grouped(Exchange.objects.filter(live, cash_session=session, difference__gt=0), 'difference')
    voided_sales = _grouped(Sale.objects.filter(void_cash_session=session), 'total')
    voided_exchanges = _grouped(Exchange.objects.filter(void_cash_session=session), 'difference')
    rows, totals = _build_rows(sold, exchanged, voided_sales, voided_exchanges)

    moved = {
        row['kind']: row['total']
        for row in CashMovement.objects.filter(session=session).order_by().values('kind').annotate(total=Sum('amount'))
    }
    movements_in, movements_out = moved.get(CashMovement.INGRESO, ZERO), moved.get(CashMovement.EGRESO, ZERO)
    cash = next(row for row in rows if row['payment_method'] == PaymentMethod.EFECTIVO)
    return {
        'by_payment_method': rows, 'totals': totals,
        'movements_in': movements_in, 'movements_out': movements_out,
        'expected_cash': session.opening_cash + cash['net'] + movements_in - movements_out,
    }
