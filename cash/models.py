from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

__all__ = ['CashSession', 'CashMovement']


class CashSession(models.Model):
    """
    Turno de caja de un usuario: del momento en que abre con un efectivo inicial hasta que cierra contando lo que
    hay. Un usuario tiene a lo sumo uno abierto, y sólo vale el día (hora local) en que se abrió: pasada la
    medianoche está **vencido** (`is_stale`) y hay que cerrarlo para seguir operando.

    Cada venta y cada cambio del local guardan su turno. Al cerrar se calcula el efectivo esperado UNA vez y
    queda congelado junto con lo contado y la diferencia; un cierre no se reabre ni se edita. Si se cierra un
    turno vencido, `closed_at` es el fin del día de apertura (a efectos contables) y `closed_recorded_at` el
    momento real en que se cerró.
    """

    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='cash_sessions', verbose_name='abierto por',
    )
    opened_at = models.DateTimeField('apertura', default=timezone.now, db_index=True)
    opening_cash = models.DecimalField('efectivo inicial', max_digits=12, decimal_places=2)
    suggested_opening_cash = models.DecimalField(
        'efectivo inicial sugerido', max_digits=12, decimal_places=2, null=True, blank=True,
        help_text='Lo contado en el último cierre del usuario: si difiere de `opening_cash`, quedó registrado.',
    )
    closed_at = models.DateTimeField('cierre', null=True, blank=True, db_index=True)
    closed_recorded_at = models.DateTimeField(
        'cerrado realmente el', null=True, blank=True, help_text='Momento real del cierre (`closed_at` puede ser el fin del día de apertura).',
    )
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='cerrado por',
    )
    counted_cash = models.DecimalField('efectivo contado', max_digits=12, decimal_places=2, null=True, blank=True)
    expected_cash = models.DecimalField(
        'efectivo esperado', max_digits=12, decimal_places=2, null=True, blank=True, help_text='Congelado al cerrar.',
    )
    difference = models.DecimalField(
        'diferencia', max_digits=12, decimal_places=2, null=True, blank=True, help_text='Contado − esperado.',
    )
    note = models.CharField('nota', max_length=500, blank=True)

    class Meta:
        verbose_name = 'turno de caja'
        verbose_name_plural = 'turnos de caja'
        ordering = ['-opened_at', '-id']
        permissions = [
            ('close_cashsession', 'Puede cerrar su propio turno de caja'),
            ('close_any_cashsession', 'Puede cerrar el turno de caja de otro usuario'),
            ('view_all_cashsession', 'Puede ver los turnos de caja de todos'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['opened_by'], condition=Q(closed_at__isnull=True), name='cashsession_one_open_per_user',
            ),
            models.CheckConstraint(condition=Q(opening_cash__gte=0), name='cashsession_opening_cash_gte_0'),
            models.CheckConstraint(
                condition=Q(counted_cash__isnull=True) | Q(counted_cash__gte=0), name='cashsession_counted_cash_gte_0',
            ),
        ]

    @property
    def is_open(self):
        return self.closed_at is None

    @property
    def is_stale(self):
        """Abierto desde un día anterior (hora local): hay que cerrarlo para seguir operando."""
        return self.is_open and timezone.localdate(self.opened_at) < timezone.localdate()

    def __str__(self):
        return f'Turno #{self.pk}'


class CashMovement(models.Model):
    """
    Movimiento manual de efectivo de un turno abierto (retiro, gasto, depósito, ingreso). Lo registra el
    Administrador. Es inmutable: un error se corrige con otro movimiento en un turno abierto.
    """

    INGRESO, EGRESO = 'ingreso', 'egreso'
    KIND_CHOICES = [(INGRESO, 'Ingreso'), (EGRESO, 'Egreso')]

    RETIRO, GASTO, DEPOSITO_BANCO, INGRESO_MANUAL, OTRO = 'retiro', 'gasto', 'deposito_banco', 'ingreso', 'otro'
    REASON_CHOICES = [
        (RETIRO, 'Retiro'), (GASTO, 'Gasto'), (DEPOSITO_BANCO, 'Depósito en banco'),
        (INGRESO_MANUAL, 'Ingreso'), (OTRO, 'Otro'),
    ]
    # Motivos que sólo valen para un sentido (`otro` vale para los dos).
    EGRESO_REASONS = (RETIRO, GASTO, DEPOSITO_BANCO)
    INGRESO_REASONS = (INGRESO_MANUAL,)

    session = models.ForeignKey(CashSession, on_delete=models.PROTECT, related_name='movements', verbose_name='turno')
    kind = models.CharField('tipo', max_length=10, choices=KIND_CHOICES)
    reason = models.CharField('motivo', max_length=20, choices=REASON_CHOICES)
    amount = models.DecimalField('monto', max_digits=12, decimal_places=2)
    note = models.CharField('nota', max_length=500, blank=True)
    created_at = models.DateTimeField('fecha', auto_now_add=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
        verbose_name='registrado por',
    )

    class Meta:
        verbose_name = 'movimiento de caja'
        verbose_name_plural = 'movimientos de caja'
        ordering = ['-created_at', '-id']
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name='cashmovement_amount_gt_0')]

    def __str__(self):
        return f'{self.get_kind_display()} {self.amount}'
