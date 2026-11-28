from django.contrib import admin

from cash.models import CashMovement, CashSession


class ReadOnlyAdmin(admin.ModelAdmin):
    """Sólo consulta: los turnos y movimientos se manejan únicamente por `cash.services`."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class CashMovementInline(admin.TabularInline):
    model = CashMovement
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(CashSession)
class CashSessionAdmin(ReadOnlyAdmin):
    list_display = ('id', 'opened_by', 'opened_at', 'closed_at', 'opening_cash', 'expected_cash', 'counted_cash', 'difference')
    list_filter = ('opened_by',)
    date_hierarchy = 'opened_at'
    inlines = [CashMovementInline]


@admin.register(CashMovement)
class CashMovementAdmin(ReadOnlyAdmin):
    list_display = ('id', 'session', 'kind', 'reason', 'amount', 'created_at', 'created_by')
    list_filter = ('kind', 'reason')
    date_hierarchy = 'created_at'
