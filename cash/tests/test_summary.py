from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from products.models import Product, ProductVariant
from products.tests.test_variants import VariantFixtureMixin
from sales.models import Exchange, PaymentMethod, Sale
from sales.services import create_exchange, create_sale, void_exchange, void_sale
from sales.tests.test_services import user_with
from stock.models import StockMovement
from stock.services import apply_movements
from users.models import User

D = Decimal
URL = '/api/cash/summary/'
CASH, QR, DEBIT = PaymentMethod.EFECTIVO, PaymentMethod.QR, PaymentMethod.TARJETA_DEBITO
DAY = '2026-11-20'


def utc(day, hour=15, minute=0):
    """Instante UTC; con hora 15 es mediodía en Buenos Aires (UTC-3), lejos de cualquier borde."""
    return datetime.fromisoformat(f'{day}T{hour:02d}:{minute:02d}:00').replace(tzinfo=dt_timezone.utc)


class CashSummaryFixtureMixin(VariantFixtureMixin):
    def setUp(self):
        super().setUp()
        self.a = self.make()  # producto de $100
        self.b = self.make(color=self.red)
        apply_movements([(self.a, 50), (self.b, 50)], StockMovement.INGRESO, StockMovement.COMPRA)
        self.seller = user_with('seller@test.com', 'view_cash_summary', 'add_sale', 'view_sale')
        self.other = user_with('other@test.com', 'view_cash_summary')
        self.admin = user_with(
            'admin@test.com', 'view_all_cash_summary', 'view_cash_summary', 'apply_discount', 'void_sale', 'void_exchange',
        )
        self.api = self.client_for(self.seller)
        self.admin_api = self.client_for(self.admin)

    def client_for(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api

    def sell(self, lines=None, method=CASH, user=None, at=None, **kw):
        sale, _ = create_sale(user or self.seller, lines or [(self.a, 1)], method, **kw)
        if at:
            Sale.objects.filter(pk=sale.pk).update(created_at=at)
        return Sale.objects.get(pk=sale.pk)

    def void(self, sale, at=None):
        sale = void_sale(sale, user=self.admin, reason='Error de carga')
        if at:
            Sale.objects.filter(pk=sale.pk).update(voided_at=at)
        return Sale.objects.get(pk=sale.pk)

    def summary(self, api=None, **params):
        response = (api or self.admin_api).get(URL, params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    @staticmethod
    def row(data, method):
        return next(r for r in data['by_payment_method'] if r['payment_method'] == method)


class SummaryTotalsTests(CashSummaryFixtureMixin, TestCase):
    def test_empty_day_has_the_five_methods_in_zero(self):
        data = self.summary(date_from=DAY, date_to=DAY)
        self.assertEqual([r['payment_method'] for r in data['by_payment_method']], [m for m, _ in PaymentMethod.choices])
        self.assertTrue(all(r['net'] == '0.00' and r['sales_count'] == 0 for r in data['by_payment_method']))
        self.assertEqual(data['totals']['net'], '0.00')
        self.assertEqual(data['totals']['discounts_given'], '0.00')

    def test_sales_grouped_by_payment_method(self):
        at = utc(DAY)
        self.sell([(self.a, 2)], CASH, at=at)
        self.sell([(self.b, 1)], CASH, at=at)
        self.sell([(self.a, 1)], QR, at=at)
        data = self.summary(date_from=DAY, date_to=DAY)
        cash, qr = self.row(data, CASH), self.row(data, QR)
        self.assertEqual((cash['sales_total'], cash['sales_count'], cash['net']), ('300.00', 2, '300.00'))
        self.assertEqual((qr['sales_total'], qr['sales_count']), ('100.00', 1))
        self.assertEqual(self.row(data, DEBIT)['sales_count'], 0)
        self.assertEqual((data['totals']['sales_total'], data['totals']['sales_count'], data['totals']['net']),
                         ('400.00', 3, '400.00'))

    def test_discounts_given_only_counts_completed_sales(self):
        at = utc(DAY)
        self.sell([(self.a, 2)], CASH, user=self.admin, at=at, discount_percent=10)  # 200 → 180
        voided = self.sell([(self.a, 1)], CASH, user=self.admin, at=at, discount_percent=10)  # 100 → 90
        self.void(voided, at=utc(DAY, 16))
        self.assertEqual(self.summary(date_from=DAY, date_to=DAY)['totals']['discounts_given'], '20.00')

    def test_default_is_today(self):
        self.sell()  # hoy
        today = self.summary()
        self.assertEqual(today['totals']['sales_count'], 1)
        self.assertEqual(today['date_from'], today['date_to'])
        self.assertEqual(self.summary(date_from=DAY, date_to=DAY)['totals']['sales_count'], 0)

    def test_range_is_inclusive_in_local_time(self):
        # 2026-11-21 02:30 UTC son las 23:30 del 20 en Buenos Aires: cuenta el 20, no el 21.
        self.sell(at=utc('2026-11-21', 2, 30))
        self.assertEqual(self.summary(date_from='2026-11-20', date_to='2026-11-20')['totals']['sales_count'], 1)
        self.assertEqual(self.summary(date_from='2026-11-21', date_to='2026-11-21')['totals']['sales_count'], 0)
        # 2026-11-21 03:00 UTC son las 00:00 del 21: ya es otro día.
        Sale.objects.update(created_at=utc('2026-11-21', 3, 0))
        self.assertEqual(self.summary(date_from='2026-11-20', date_to='2026-11-20')['totals']['sales_count'], 0)
        self.assertEqual(self.summary(date_from='2026-11-20', date_to='2026-11-21')['totals']['sales_count'], 1)


class SummaryExchangesTests(CashSummaryFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        product = Product.objects.create(name='Abrigo', category=self.category, sale_price=D('150'))
        self.dear = ProductVariant.objects.create(product=product, color=self.blue, size=self.m)
        apply_movements([(self.dear, 10)], StockMovement.INGRESO, StockMovement.COMPRA)
        self.sale = self.sell([(self.a, 2)], CASH, at=utc(DAY))

    def exchange(self, new, payment_method='', at=None):
        exchange = create_exchange(
            self.seller, self.sale, [(self.sale.items.get(variant=self.a), 1)], new, payment_method=payment_method,
        )
        if at:
            Exchange.objects.filter(pk=exchange.pk).update(created_at=at)
        return Exchange.objects.get(pk=exchange.pk)

    def test_exchange_difference_counts_in_its_payment_method(self):
        self.exchange([(self.dear, 1)], payment_method=QR, at=utc(DAY, 18))  # 150 − 100 = 50
        data = self.summary(date_from=DAY, date_to=DAY)
        qr = self.row(data, QR)
        self.assertEqual((qr['exchanges_total'], qr['exchanges_count'], qr['sales_total'], qr['net']), ('50.00', 1, '0.00', '50.00'))
        self.assertEqual(self.row(data, CASH)['net'], '200.00')  # la venta original, sin tocar
        self.assertEqual(data['totals']['net'], '250.00')

    def test_exchange_without_difference_moves_no_money(self):
        self.exchange([(self.b, 1)], at=utc(DAY, 18))  # $100 por $100
        self.exchange([], at=utc(DAY, 18))  # no se lleva nada
        data = self.summary(date_from=DAY, date_to=DAY)
        self.assertEqual((data['totals']['exchanges_total'], data['totals']['exchanges_count']), ('0.00', 0))
        self.assertEqual(data['totals']['net'], '200.00')

    def test_voided_exchange_subtracts_on_the_day_it_was_voided(self):
        exchange = self.exchange([(self.dear, 1)], payment_method=QR, at=utc(DAY, 18))
        void_exchange(exchange, user=self.admin, reason='Error')
        Exchange.objects.filter(pk=exchange.pk).update(voided_at=utc('2026-11-22'))
        first, later = self.summary(date_from=DAY, date_to=DAY), self.summary(date_from='2026-11-22', date_to='2026-11-22')
        self.assertEqual((self.row(first, QR)['exchanges_total'], self.row(first, QR)['net']), ('50.00', '50.00'))
        self.assertEqual((self.row(later, QR)['voids_total'], self.row(later, QR)['voids_count'], self.row(later, QR)['net']),
                         ('-50.00', 1, '-50.00'))


class SummaryVoidsTests(CashSummaryFixtureMixin, TestCase):
    def test_void_the_same_day_nets_to_zero(self):
        sale = self.sell(at=utc(DAY))
        self.void(sale, at=utc(DAY, 20))
        row = self.row(self.summary(date_from=DAY, date_to=DAY), CASH)
        self.assertEqual((row['sales_total'], row['voids_total'], row['net']), ('100.00', '-100.00', '0.00'))

    def test_past_days_never_change_when_a_sale_is_voided_later(self):
        sale = self.sell(at=utc(DAY))
        self.void(sale, at=utc('2026-11-23'))
        before, after = self.summary(date_from=DAY, date_to=DAY), self.summary(date_from='2026-11-23', date_to='2026-11-23')
        self.assertEqual((self.row(before, CASH)['net'], before['totals']['voids_count']), ('100.00', 0))
        self.assertEqual((self.row(after, CASH)['sales_total'], self.row(after, CASH)['net'], after['totals']['voids_count']),
                         ('0.00', '-100.00', 1))
        both = self.summary(date_from=DAY, date_to='2026-11-23')
        self.assertEqual(both['totals']['net'], '0.00')

    def test_void_is_attributed_to_the_original_seller_not_to_who_voids(self):
        sale = self.sell(user=self.seller, at=utc(DAY))
        self.void(sale, at=utc('2026-11-23'))  # lo anula el admin
        mine = self.summary(api=self.api, date_from='2026-11-23', date_to='2026-11-23')
        admins = self.summary(date_from='2026-11-23', date_to='2026-11-23', created_by=self.admin.pk)
        self.assertEqual(mine['totals']['net'], '-100.00')
        self.assertEqual(admins['totals']['net'], '0.00')


class SummaryPermissionsTests(CashSummaryFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.sell(user=self.seller, at=utc(DAY))
        self.sell([(self.b, 3)], user=self.admin, at=utc(DAY))

    def test_no_permission_is_forbidden_and_anonymous_unauthorized(self):
        nobody = self.client_for(user_with('nobody@test.com', 'view_sale'))
        self.assertEqual(nobody.get(URL).status_code, 403)
        self.assertEqual(APIClient().get(URL).status_code, 401)

    def test_own_cash_only_sees_what_they_registered(self):
        data = self.summary(api=self.api, date_from=DAY, date_to=DAY)
        self.assertEqual((data['totals']['sales_total'], data['created_by']), ('100.00', self.seller.pk))

    def test_own_cash_can_not_ask_for_someone_else(self):
        self.assertEqual(self.api.get(URL, {'created_by': self.admin.pk}).status_code, 403)
        self.assertEqual(self.api.get(URL, {'created_by': self.seller.pk}).status_code, 200)

    def test_all_cash_sees_everything_and_can_filter(self):
        self.assertEqual(self.summary(date_from=DAY, date_to=DAY)['totals']['sales_total'], '400.00')
        self.assertEqual(self.summary(date_from=DAY, date_to=DAY)['created_by'], None)
        self.assertEqual(self.summary(date_from=DAY, date_to=DAY, created_by=self.admin.pk)['totals']['sales_total'], '300.00')


class SummaryValidationTests(CashSummaryFixtureMixin, TestCase):
    def test_invalid_ranges(self):
        for params in (
            {'date_from': '2026-11-21', 'date_to': '2026-11-20'},
            {'date_from': '2025-01-01', 'date_to': '2026-11-20'},  # más de un año
            {'date_from': 'ayer', 'date_to': '2026-11-20'},
            {'date_from': '2026-11-20'},  # falta date_to
            {'date_to': '2026-11-20'},  # falta date_from
            {'created_by': 'x'},
        ):
            with self.subTest(params=params):
                self.assertEqual(self.admin_api.get(URL, params).status_code, 400)

    def test_a_full_year_is_allowed(self):
        self.assertEqual(self.admin_api.get(URL, {'date_from': '2026-01-01', 'date_to': '2026-12-31'}).status_code, 200)


class SummaryRolesTests(CashSummaryFixtureMixin, TestCase):
    """Con los roles reales (`seed_roles`): el Vendedor ve su caja, el Administrador la de todos."""

    def setUp(self):
        super().setUp()
        call_command('seed_roles', stdout=StringIO(), stderr=StringIO())

    def api_for(self, role):
        user = User.objects.create_user(email=f'{role.lower()}@roles.com', password='x')
        user.groups.add(Group.objects.get(name=role))
        return self.client_for(User.objects.get(pk=user.pk)), user

    def test_roles(self):
        seller_api, seller = self.api_for('Vendedor')
        admin_api, _ = self.api_for('Administrador')
        self.sell(user=seller, at=utc(DAY))
        self.sell(user=self.seller, at=utc(DAY))
        own = seller_api.get(URL, {'date_from': DAY, 'date_to': DAY})
        everything = admin_api.get(URL, {'date_from': DAY, 'date_to': DAY})
        self.assertEqual((own.status_code, own.data['totals']['sales_total']), (200, '100.00'))
        self.assertEqual((everything.status_code, everything.data['totals']['sales_total']), (200, '200.00'))
        self.assertEqual(seller_api.get(URL, {'created_by': self.seller.pk}).status_code, 403)
