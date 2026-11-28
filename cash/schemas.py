"""
Documentación OpenAPI (drf-spectacular) de las views de `cash`.

Ver `core/schemas.py` para la convención general: la documentación vive acá, no en `views.py`.
"""
from drf_spectacular.utils import OpenApiExample, OpenApiResponse, extend_schema, extend_schema_view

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
from core.schemas import FORBIDDEN, NOT_FOUND, UNAUTHORIZED, VALIDATION_ERROR

__all__ = ['CASH_SUMMARY_VIEWSET_SCHEMA', 'CASH_SESSION_VIEWSET_SCHEMA', 'CASH_MOVEMENT_VIEWSET_SCHEMA']

CONFLICT = OpenApiResponse(
    description=(
        'Hay que abrir o cerrar un turno para continuar. El cuerpo trae `detail`, `code` (`no_open_session`: no tenés un '
        'turno abierto; `session_stale`: tu turno es de un día anterior, cerralo) y, en `session_stale`, el id `session`.'
    ),
)

_ROW = {
    'payment_method': 'efectivo', 'payment_method_display': 'Efectivo', 'sales_total': '120000.00',
    'sales_count': 8, 'exchanges_total': '5000.00', 'exchanges_count': 1, 'voids_total': '-10000.00',
    'voids_count': 1, 'net': '115000.00',
}
_EXAMPLE = {
    'date_from': '2026-11-28', 'date_to': '2026-11-28', 'created_by': None,
    'by_payment_method': [_ROW],
    'totals': {
        'sales_total': '120000.00', 'sales_count': 8, 'exchanges_total': '5000.00', 'exchanges_count': 1,
        'voids_total': '-10000.00', 'voids_count': 1, 'net': '115000.00', 'discounts_given': '6000.00',
    },
}

CASH_SUMMARY_VIEWSET_SCHEMA = extend_schema_view(
    list=extend_schema(
        tags=['Cash'],
        summary='Resumen de caja por medio de pago',
        description=(
            'Requiere `sales.view_cash_summary` (la propia caja: sólo lo que registró el usuario) o '
            '`sales.view_all_cash_summary` (todos; `created_by` filtra por usuario). Con sólo el primero, pedir '
            'otro `created_by` responde 403. Parámetros: `date_from` y `date_to` (YYYY-MM-DD, inclusivos, hora de '
            'Buenos Aires; van las dos o ninguna, y sin ninguna es hoy; máximo 366 días).\n\n'
            '**Contabilidad por fecha del evento**: una venta, o la diferencia a pagar de un cambio, suma el día en '
            'que se hizo; anularla resta (`voids_total`, negativo) el día en que se anuló. Un día pasado nunca cambia '
            'por una anulación posterior. Las anulaciones se atribuyen al vendedor que registró la venta o el cambio, '
            'no a quien anula. Los cambios sin diferencia a pagar no mueven plata y no cuentan. `net` = ventas + '
            'cambios + anulaciones. `discounts_given` suma el descuento de las ventas completadas del rango. '
            'Siempre vienen los cinco medios de pago, aunque estén en 0. Los importes viajan como texto.'
        ),
        parameters=[CashSummaryQuerySerializer],
        examples=[OpenApiExample('Resumen', value=_EXAMPLE, response_only=True)],
        responses={200: CashSummarySerializer, 400: VALIDATION_ERROR, 401: UNAUTHORIZED, 403: FORBIDDEN},
    ),
)

_SESSION = {
    'id': 7, 'opened_by': 2, 'opened_by_email': 'vendedor@demo.com', 'opened_at': '2026-11-28T12:00:00Z',
    'opening_cash': '5000.00', 'suggested_opening_cash': '5000.00', 'status': 'closed', 'is_stale': False,
    'closed_at': '2026-11-28T22:00:00Z', 'closed_recorded_at': '2026-11-28T22:00:00Z', 'closed_by': 2,
    'closed_by_email': 'vendedor@demo.com', 'counted_cash': '124000.00', 'expected_cash': '125000.00',
    'difference': '-1000.00', 'note': 'Faltó el vuelto de una venta',
}

CASH_SESSION_VIEWSET_SCHEMA = extend_schema_view(
    list=extend_schema(
        tags=['Cash'],
        summary='Listar turnos de caja',
        description=(
            'Requiere `cash.view_cashsession`. Cada usuario ve sus turnos; con `cash.view_all_cashsession`, los de todos. '
            'Filtros: `status` (`open`, `closed`), `stale=true` (abiertos de un día anterior, que hay que cerrar), '
            '`opened_by`, `date_from` y `date_to` (de apertura, inclusivos, hora de Buenos Aires). `ordering`: '
            '`opened_at`, `closed_at`, `id`. `expected_cash` viene siempre (en vivo si está abierto, congelado al cerrar).'
        ),
        examples=[OpenApiExample('Fila', value=_SESSION, response_only=True)],
        responses={200: CashSessionSerializer(many=True), 401: UNAUTHORIZED, 403: FORBIDDEN},
    ),
    retrieve=extend_schema(
        tags=['Cash'],
        summary='Ver un turno',
        description=(
            'Requiere `cash.view_cashsession`. Además de la fila trae `by_payment_method` y `totals` (lo que pasó en el '
            'turno), `movements_in` / `movements_out`, las `sales` y `exchanges` registradas en él, las `voids` (anulaciones '
            'de algo de un turno ya cerrado que restaron de este efectivo) y, con `cash.view_cashmovement`, `movements`. '
            '`expected_cash` = efectivo inicial + ventas y diferencias de cambios en efectivo − anulaciones restadas + '
            'movimientos. Con el turno cerrado, `expected_cash`, `counted_cash` y `difference` están congelados.'
        ),
        responses={200: CashSessionDetailSerializer, 401: UNAUTHORIZED, 403: FORBIDDEN, 404: NOT_FOUND},
    ),
    create=extend_schema(
        tags=['Cash'],
        summary='Abrir mi turno',
        description=(
            'Requiere `cash.add_cashsession`. Un usuario tiene un solo turno abierto, y vale el día en que se abre. '
            '`opening_cash` es opcional: sin enviarlo se usa lo contado en tu último cierre (o 0); lo sugerido queda en '
            '`suggested_opening_cash`, así se ve si se abrió con otro valor. Si ya tenés uno abierto, 400; si es de un día '
            'anterior, 409 `session_stale` (cerralo primero).'
        ),
        request=CashSessionOpenSerializer,
        responses={201: CashSessionDetailSerializer, 400: VALIDATION_ERROR, 401: UNAUTHORIZED, 403: FORBIDDEN, 409: CONFLICT},
    ),
    current=extend_schema(
        tags=['Cash'],
        summary='Mi turno abierto',
        description=(
            'Requiere `cash.view_cashsession`. El turno abierto del usuario, con `is_stale: true` si es de un día '
            'anterior (el front debe pedir cerrarlo antes de seguir). Sin turno abierto responde 404 con `code: '
            'no_open_session` y `suggested_opening_cash` (lo que se sugiere al abrir).'
        ),
        responses={200: CashSessionDetailSerializer, 401: UNAUTHORIZED, 403: FORBIDDEN, 404: NOT_FOUND},
    ),
    close=extend_schema(
        tags=['Cash'],
        summary='Cerrar un turno',
        description=(
            'Requiere `cash.close_cashsession` (el propio) o `cash.close_any_cashsession` (también el de otro). Recibe lo '
            'contado (`counted_cash`); calcula el efectivo esperado una sola vez y lo congela junto con la diferencia '
            '(contado − esperado). Con diferencia, `note` es obligatoria (400). Un turno vencido se cierra con `closed_at` '
            '= fin del día de apertura (`closed_recorded_at` es el momento real). No se reabre.'
        ),
        request=CashSessionCloseSerializer,
        responses={
            200: CashSessionDetailSerializer, 400: VALIDATION_ERROR, 401: UNAUTHORIZED, 403: FORBIDDEN, 404: NOT_FOUND,
        },
    ),
)

CASH_MOVEMENT_VIEWSET_SCHEMA = extend_schema_view(
    list=extend_schema(
        tags=['Cash'],
        summary='Listar movimientos de caja',
        description=(
            'Requiere `cash.view_cashmovement`. Filtros: `session`, `kind` (`ingreso`, `egreso`), `reason`, `created_by`, '
            '`date_from` y `date_to` (inclusivos, hora de Buenos Aires). `ordering`: `created_at`, `amount`, `id`.'
        ),
        responses={200: CashMovementSerializer(many=True), 401: UNAUTHORIZED, 403: FORBIDDEN},
    ),
    retrieve=extend_schema(
        tags=['Cash'],
        summary='Ver un movimiento de caja',
        description='Requiere `cash.view_cashmovement`.',
        responses={200: CashMovementSerializer, 401: UNAUTHORIZED, 403: FORBIDDEN, 404: NOT_FOUND},
    ),
    create=extend_schema(
        tags=['Cash'],
        summary='Registrar un movimiento de caja',
        description=(
            'Requiere `cash.add_cashmovement` (hoy, sólo Administrador). El turno debe estar abierto y vigente. Motivos: '
            '`retiro`, `gasto`, `deposito_banco` (egresos), `ingreso` (ingreso) y `otro` (ambos, con nota obligatoria). '
            'No se edita ni se borra: un error se corrige con otro movimiento.'
        ),
        request=CashMovementCreateSerializer,
        responses={
            201: CashMovementSerializer, 400: VALIDATION_ERROR, 401: UNAUTHORIZED, 403: FORBIDDEN, 409: CONFLICT,
        },
    ),
)
