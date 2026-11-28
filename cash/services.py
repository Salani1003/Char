"""
Servicios de caja: turnos y movimientos manuales. Toda escritura pasa por acá (los endpoints son finos).

Concurrencia: abrir/cerrar/registrar movimientos y las operaciones de `sales.services` bloquean la fila del turno
(`select_for_update`) y vuelven a validar que siga abierto y vigente, así una venta no puede entrar justo mientras
se cierra el turno. Orden de bloqueo: primero la venta o el cambio (si hay), después los turnos por id ascendente.
"""
from datetime import datetime, time
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from cash.exceptions import CashError, NoOpenSession, SessionStale
from cash.models import CashMovement, CashSession
from cash.reports import session_breakdown

__all__ = [
    'get_open_session', 'require_open_session', 'lock_open_session', 'lock_sessions', 'suggested_opening_cash',
    'open_session', 'close_session', 'add_movement',
]


def get_open_session(user):
    """El turno abierto del usuario (vigente o vencido), o `None`."""
    return CashSession.objects.filter(opened_by=user, closed_at__isnull=True).first()


def require_open_session(user):
    """
    El turno con el que el usuario puede operar ahora. `NoOpenSession` (409) si no tiene uno abierto y
    `SessionStale` (409) si quedó abierto de un día anterior. Es una lectura sin bloqueo: quien guarda algo
    en el turno lo vuelve a validar con `lock_open_session`.
    """
    session = get_open_session(user)
    if session is None:
        raise NoOpenSession()
    if session.is_stale:
        raise SessionStale(session)
    return session


def lock_open_session(session):
    """Bloquea el turno (dentro de una transacción) y revalida que siga abierto y vigente. Devuelve el turno fresco."""
    locked = CashSession.objects.select_for_update().get(pk=session.pk)
    if not locked.is_open:
        raise NoOpenSession('Tu turno ya está cerrado: abrí otro para poder operar.')
    if locked.is_stale:
        raise SessionStale(locked)
    return locked


def lock_sessions(*ids):
    """Bloquea varios turnos en orden de id (evita deadlocks). Devuelve `{id: turno}`; ignora los `None`."""
    ids = sorted({pk for pk in ids if pk})
    return {s.pk: s for s in CashSession.objects.select_for_update().filter(pk__in=ids).order_by('pk')}


def suggested_opening_cash(user):
    """Lo contado en el último cierre del usuario (0 si no tiene): el efectivo inicial que se sugiere al abrir."""
    last = CashSession.objects.filter(opened_by=user, closed_at__isnull=False).order_by('-closed_recorded_at', '-id').first()
    return last.counted_cash if last and last.counted_cash is not None else Decimal('0.00')


def open_session(user, opening_cash=None):
    """
    Abre el turno del usuario. Sin `opening_cash` toma el sugerido (lo contado en su último cierre); si se envía
    otro valor, el sugerido queda registrado en `suggested_opening_cash`. Un usuario tiene un solo turno abierto:
    si el que tiene quedó de un día anterior, `SessionStale` (hay que cerrarlo primero).
    """
    with transaction.atomic():
        existing = get_open_session(user)
        if existing:
            if existing.is_stale:
                raise SessionStale(existing)
            raise CashError({'detail': 'Ya tenés un turno abierto.'})
        suggested = suggested_opening_cash(user)
        try:
            with transaction.atomic():
                return CashSession.objects.create(
                    opened_by=user, opening_cash=suggested if opening_cash is None else opening_cash,
                    suggested_opening_cash=suggested,
                )
        except IntegrityError:  # dos pedidos a la vez: gana uno
            raise CashError({'detail': 'Ya tenés un turno abierto.'})


def _end_of_day(moment):
    """Las 23:59:59 (hora local) del día de `moment`."""
    local = timezone.localtime(moment)
    return timezone.make_aware(datetime.combine(local.date(), time(23, 59, 59)))


def close_session(session, user, counted_cash, note=''):
    """
    Cierra el turno: calcula el efectivo esperado una sola vez y lo congela junto con lo contado y la diferencia
    (contado − esperado). Con diferencia, la nota es obligatoria. Cada uno cierra su turno; cerrar el de otro
    exige `cash.close_any_cashsession`. Un turno vencido se cierra con `closed_at` = fin del día de apertura y
    `closed_recorded_at` = ahora. No se reabre.
    """
    note = (note or '').strip()
    with transaction.atomic():
        session = CashSession.objects.select_for_update().get(pk=session.pk)
        if not session.is_open:
            raise CashError({'detail': 'El turno ya está cerrado.'})
        if session.opened_by_id != user.pk and not user.has_perm('cash.close_any_cashsession'):
            raise PermissionDenied('Sólo podés cerrar tu propio turno.')
        expected = session_breakdown(session)['expected_cash']
        difference = counted_cash - expected
        if difference != 0 and not note:
            raise CashError({'note': 'Hay diferencia entre lo contado y lo esperado: indicá una nota.'})
        now = timezone.now()
        session.closed_at = _end_of_day(session.opened_at) if session.is_stale else now
        session.closed_recorded_at = now
        session.closed_by = user
        session.counted_cash, session.expected_cash, session.difference = counted_cash, expected, difference
        session.note = note
        session.save()
        return session


def add_movement(session, user, kind, reason, amount, note=''):
    """
    Registra un movimiento manual de efectivo en un turno abierto y vigente. Los motivos `retiro`, `gasto` y
    `deposito_banco` son egresos, `ingreso` es ingreso y `otro` vale para ambos (con nota obligatoria).
    """
    note = (note or '').strip()
    if amount is None or amount <= 0:
        raise CashError({'amount': 'El monto debe ser mayor a 0.'})
    if reason in CashMovement.EGRESO_REASONS and kind != CashMovement.EGRESO:
        raise CashError({'reason': 'Ese motivo es un egreso.'})
    if reason in CashMovement.INGRESO_REASONS and kind != CashMovement.INGRESO:
        raise CashError({'reason': 'Ese motivo es un ingreso.'})
    if reason == CashMovement.OTRO and not note:
        raise CashError({'note': 'Con el motivo "otro" indicá una nota.'})
    with transaction.atomic():
        try:
            session = lock_open_session(session)
        except NoOpenSession:
            raise CashError({'detail': 'El turno está cerrado: no admite movimientos.'})
        return CashMovement.objects.create(
            session=session, kind=kind, reason=reason, amount=amount, note=note, created_by=user,
        )
