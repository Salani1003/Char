from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

__all__ = ['CashError', 'NoOpenSession', 'SessionStale']


class CashError(ValidationError):
    """Operación de caja inválida (400)."""


class NoOpenSession(APIException):
    """El usuario necesita un turno abierto para operar (409, `code: no_open_session`)."""

    status_code = 409
    default_code = 'no_open_session'

    def __init__(self, detail='Abrí tu turno de caja para poder operar.'):
        super().__init__({'detail': detail, 'code': self.default_code})


class SessionStale(APIException):
    """El turno quedó abierto de un día anterior: hay que cerrarlo para seguir (409, `code: session_stale`)."""

    status_code = 409
    default_code = 'session_stale'

    def __init__(self, session):
        opened = timezone.localtime(session.opened_at).strftime('%d/%m/%Y')
        body = {
            'detail': f'El turno del {opened} sigue abierto: cerralo para continuar.',
            'code': self.default_code,
            'session': session.pk,
        }
        super().__init__(body)
        self.detail = body  # DRF convertiría el id en texto: acá viaja como número
