from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from cash.models import CashMovement, CashSession
from cash.services import add_movement, close_session, open_session
from products.models import Product, ProductVariant
from products.tests.test_variants import VariantFixtureMixin
from sales.models import Exchange, Sale
from sales.services import create_exchange, create_sale
from stock.models import StockMovement
from stock.services import apply_movements
from users.models import User

D = Decimal
SESSIONS, MOVEMENTS, SALES, EXCHANGES = '/api/cash-sessions/', '/api/cash-movements/', '/api/sales/', '/api/exchanges/'
CASH, QR = 'efectivo', 'qr'


class CashFixtureMixin(VariantFixtureMixin):
    """Vendedor y Administrador con los roles reales (`seed_roles`) y stock para vender."""

    def setUp(self):
        super().setUp()
        call_command('seed_roles', stdout=StringIO(), stderr=StringIO())
        self.a = self.make()  # producto de $100
        self.b = self.make(color=self.red)
        product = Product.objects.create(name='Abrigo', category=self.category, sale_price=D('150'))
        self.dear = ProductVariant.objects.create(product=product, color=self.blue, size=self.m)
        apply_movements([(self.a, 100), (self.b, 100), (self.dear, 100)], StockMovement.INGRESO, StockMovement.COMPRA)
        self.seller = self.user('seller', 'Vendedor')
        self.other_seller = self.user('seller2', 'Vendedor')
        self.admin = self.user('admin', 'Administrador')
        self.seller_api, self.admin_api = self.api(self.seller), self.api(self.admin)

    def user(self, name, role):
        user = User.objects.create_user(email=f'{name}@test.com', password='x')
        user.groups.add(Group.objects.get(name=role))
        return User.objects.get(pk=user.pk)

    def api(self, user):
        api = APIClient()
        api.force_authenticate(User.objects.get(pk=user.pk))  # sin el caché de permisos
        return api

    def session(self, user, opening='0', **kw):
        return open_session(user, opening_cash=D(opening), **kw)

    def sell(self, session, lines=None, method=CASH, **kw):
        user = session.opened_by
        return create_sale(user, lines or [(self.a, 1)], method, cash_session=session, **kw)[0]

    def exchange(self, session, sale, new=None, method=CASH):
        item = sale.items.first()
        return create_exchange(
            session.opened_by, sale, [(item, 1)], new if new is not None else [(self.dear, 1)], payment_method=method,
            cash_session=session,
        )

    def expected(self, session):
        response = self.admin_api.get(f'{SESSIONS}{session.pk}/')
        self.assertEqual(response.status_code, 200)
        return D(response.data['expected_cash'])

    def make_stale(self, session):
        CashSession.objects.filter(pk=session.pk).update(opened_at=timezone.now() - timedelta(days=2))
        return CashSession.objects.get(pk=session.pk)


class OpenSessionTests(CashFixtureMixin, TestCase):
    def test_open_defaults_to_zero_and_current_returns_it(self):
        r = self.seller_api.post(SESSIONS, {}, format='json')
        self.assertEqual((r.status_code, r.data['opening_cash'], r.data['status'], r.data['is_stale']), (201, '0.00', 'open', False))
        self.assertEqual(r.data['expected_cash'], '0.00')
        current = self.seller_api.get(f'{SESSIONS}current/')
        self.assertEqual((current.status_code, current.data['id']), (200, r.data['id']))

    def test_current_without_session_is_404_with_suggestion(self):
        r = self.seller_api.get(f'{SESSIONS}current/')
        self.assertEqual((r.status_code, r.data['code'], r.data['suggested_opening_cash']), (404, 'no_open_session', '0.00'))

    def test_opening_cash_is_suggested_from_the_last_close(self):
        first = self.session(self.seller, '1000')
        close_session(first, self.seller, D('1000'))
        r = self.seller_api.get(f'{SESSIONS}current/')
        self.assertEqual(r.data['suggested_opening_cash'], '1000.00')
        default = self.seller_api.post(SESSIONS, {}, format='json')
        self.assertEqual((default.data['opening_cash'], default.data['suggested_opening_cash']), ('1000.00', '1000.00'))

    def test_a_different_opening_cash_is_recorded_next_to_the_suggestion(self):
        close_session(self.session(self.seller, '1000'), self.seller, D('1000'))
        r = self.seller_api.post(SESSIONS, {'opening_cash': '800.00'}, format='json')
        self.assertEqual((r.data['opening_cash'], r.data['suggested_opening_cash']), ('800.00', '1000.00'))

    def test_only_one_open_session_per_user(self):
        self.session(self.seller)
        self.assertEqual(self.seller_api.post(SESSIONS, {}, format='json').status_code, 400)
        self.assertEqual(self.admin_api.post(SESSIONS, {}, format='json').status_code, 201)  # otro usuario, otro turno

    def test_negative_opening_cash_is_400(self):
        self.assertEqual(self.seller_api.post(SESSIONS, {'opening_cash': '-1'}, format='json').status_code, 400)

    def test_visibility(self):
        mine, other = self.session(self.seller), self.session(self.other_seller)
        ids = lambda api: {row['id'] for row in api.get(SESSIONS).data['results']}
        self.assertEqual(ids(self.seller_api), {mine.pk})
        self.assertEqual(ids(self.admin_api), {mine.pk, other.pk})
        self.assertEqual(self.seller_api.get(f'{SESSIONS}{other.pk}/').status_code, 404)
        self.assertEqual(self.admin_api.get(f'{SESSIONS}{other.pk}/').status_code, 200)

    def test_anonymous_is_unauthorized(self):
        self.assertEqual(APIClient().get(SESSIONS).status_code, 401)


class CloseSessionTests(CashFixtureMixin, TestCase):
    def test_expected_adds_cash_sales_and_exchange_differences_and_movements(self):
        s = self.session(self.seller, '1000')
        sale = self.sell(s, [(self.a, 2)])  # +200 efectivo
        self.sell(s, [(self.b, 1)], method=QR)  # no es efectivo
        self.exchange(s, sale, method=CASH)  # 150 − 100 = +50 efectivo
        add_movement(s, self.admin, 'egreso', 'retiro', D('300'))
        add_movement(s, self.admin, 'ingreso', 'ingreso', D('20'))
        self.assertEqual(self.expected(s), D('1000') + 200 + 50 - 300 + 20)
        r = self.seller_api.get(f'{SESSIONS}{s.pk}/')
        cash = next(row for row in r.data['by_payment_method'] if row['payment_method'] == CASH)
        self.assertEqual((cash['sales_total'], cash['exchanges_total'], cash['net']), ('200.00', '50.00', '250.00'))
        self.assertEqual((r.data['movements_in'], r.data['movements_out']), ('20.00', '300.00'))

    def test_close_freezes_expected_counted_and_difference(self):
        s = self.session(self.seller, '100')
        self.sell(s)  # +100
        r = self.seller_api.post(f'{SESSIONS}{s.pk}/close/', {'counted_cash': '200.00'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data['status'], r.data['expected_cash'], r.data['counted_cash'], r.data['difference']),
                         ('closed', '200.00', '200.00', '0.00'))
        self.assertEqual(r.data['closed_by'], self.seller.pk)
        self.assertIsNotNone(r.data['closed_at'])
        # Un cierre no se reabre ni se recalcula.
        self.assertEqual(self.seller_api.post(f'{SESSIONS}{s.pk}/close/', {'counted_cash': '1'}, format='json').status_code, 400)

    def test_a_difference_requires_a_note(self):
        s = self.session(self.seller, '100')
        r = self.seller_api.post(f'{SESSIONS}{s.pk}/close/', {'counted_cash': '90'}, format='json')
        self.assertEqual((r.status_code, 'note' in r.data), (400, True))
        self.assertTrue(CashSession.objects.get(pk=s.pk).is_open)
        r = self.seller_api.post(f'{SESSIONS}{s.pk}/close/', {'counted_cash': '90', 'note': 'Faltó el vuelto'}, format='json')
        self.assertEqual((r.status_code, r.data['difference'], r.data['note']), (200, '-10.00', 'Faltó el vuelto'))

    def test_negative_counted_cash_is_400(self):
        s = self.session(self.seller)
        self.assertEqual(self.seller_api.post(f'{SESSIONS}{s.pk}/close/', {'counted_cash': '-5'}, format='json').status_code, 400)

    def test_close_same_day_uses_now(self):
        s = self.session(self.seller)
        closed = close_session(s, self.seller, D('0'))
        self.assertEqual(closed.closed_at, closed.closed_recorded_at)

    def test_a_seller_closes_only_their_own_session_but_the_admin_closes_any(self):
        s = self.session(self.other_seller)
        self.assertEqual(self.seller_api.post(f'{SESSIONS}{s.pk}/close/', {'counted_cash': '0'}, format='json').status_code, 404)
        r = self.admin_api.post(f'{SESSIONS}{s.pk}/close/', {'counted_cash': '0'}, format='json')
        self.assertEqual((r.status_code, r.data['closed_by']), (200, self.admin.pk))

    def test_a_voided_sale_in_the_same_open_session_stops_counting(self):
        s = self.session(self.seller)
        sale = self.sell(s, [(self.a, 3)])
        self.assertEqual(self.expected(s), D('300'))
        self.assertEqual(self.seller_api.post(f'{SALES}{sale.pk}/void/', {'reason': 'Error de carga'}, format='json').status_code, 200)
        self.assertEqual(self.expected(s), D('0'))
        self.assertIsNone(Sale.objects.get(pk=sale.pk).void_cash_session_id)

    def test_closed_session_is_not_changed_by_a_later_void(self):
        s = self.session(self.seller)
        sale = self.sell(s)
        close_session(s, self.seller, D('100'))
        admin_session = self.session(self.admin)
        self.assertEqual(self.admin_api.post(f'{SALES}{sale.pk}/void/', {'reason': 'x'}, format='json').status_code, 200)
        closed = CashSession.objects.get(pk=s.pk)
        self.assertEqual((closed.expected_cash, closed.counted_cash, closed.difference), (D('100'), D('100'), D('0')))
        detail = self.admin_api.get(f'{SESSIONS}{s.pk}/').data
        self.assertEqual(detail['expected_cash'], '100.00')  # congelado
        cash = next(row for row in detail['by_payment_method'] if row['payment_method'] == CASH)
        self.assertEqual(cash['net'], '100.00')  # y el desglose, como estaba al cerrar
        self.assertEqual(self.expected(admin_session), D('-100'))


class StaleSessionTests(CashFixtureMixin, TestCase):
    def test_a_session_from_a_previous_day_is_stale_and_blocks_operating(self):
        s = self.make_stale(self.session(self.seller))
        self.assertTrue(s.is_stale)
        current = self.seller_api.get(f'{SESSIONS}current/')
        self.assertEqual((current.status_code, current.data['is_stale']), (200, True))
        for r in (
            self.seller_api.post(SALES, {'items': [{'variant': self.a.pk, 'quantity': 1}], 'payment_method': CASH}, format='json'),
            self.seller_api.post(SESSIONS, {}, format='json'),
        ):
            self.assertEqual((r.status_code, r.data['code'], r.data['session']), (409, 'session_stale', s.pk))
        self.assertEqual(Sale.objects.count(), 0)

    def test_closing_it_dates_the_close_at_the_end_of_the_opening_day(self):
        s = self.make_stale(self.session(self.seller))
        r = self.seller_api.post(f'{SESSIONS}{s.pk}/close/', {'counted_cash': '0'}, format='json')
        self.assertEqual(r.status_code, 200)
        closed = CashSession.objects.get(pk=s.pk)
        local = timezone.localtime(closed.closed_at)
        self.assertEqual((local.date(), local.strftime('%H:%M:%S')), (timezone.localdate(s.opened_at), '23:59:59'))
        self.assertAlmostEqual(closed.closed_recorded_at.timestamp(), timezone.now().timestamp(), delta=5)  # el cierre real
        # Cerrado, puede abrir uno nuevo de hoy y vender.
        self.assertEqual(self.seller_api.post(SESSIONS, {}, format='json').status_code, 201)
        r = self.seller_api.post(SALES, {'items': [{'variant': self.a.pk, 'quantity': 1}], 'payment_method': CASH}, format='json')
        self.assertEqual(r.status_code, 201)

    def test_a_stale_session_of_someone_else_does_not_block_the_others(self):
        self.make_stale(self.session(self.other_seller))
        self.session(self.seller)
        r = self.seller_api.post(SALES, {'items': [{'variant': self.a.pk, 'quantity': 1}], 'payment_method': CASH}, format='json')
        self.assertEqual(r.status_code, 201)

    def test_the_admin_finds_stale_sessions(self):
        stale = self.make_stale(self.session(self.other_seller))
        self.session(self.seller)
        rows = self.admin_api.get(SESSIONS, {'stale': 'true'}).data['results']
        self.assertEqual([row['id'] for row in rows], [stale.pk])
        closed = self.admin_api.get(SESSIONS, {'status': 'closed'}).data['results']
        self.assertEqual(closed, [])

    def test_a_stale_session_blocks_voiding_inside_it_and_movements(self):
        s = self.session(self.seller)
        sale = self.sell(s)
        s = self.make_stale(s)
        r = self.seller_api.post(f'{SALES}{sale.pk}/void/', {'reason': 'x'}, format='json')
        self.assertEqual((r.status_code, r.data['code']), (409, 'session_stale'))
        r = self.admin_api.post(MOVEMENTS, {'session': s.pk, 'kind': 'egreso', 'reason': 'retiro', 'amount': '10'}, format='json')
        self.assertEqual((r.status_code, r.data['code']), (409, 'session_stale'))


class SellingNeedsASessionTests(CashFixtureMixin, TestCase):
    payload = None

    def setUp(self):
        super().setUp()
        self.payload = {'items': [{'variant': self.a.pk, 'quantity': 2}], 'payment_method': CASH}

    def test_selling_without_an_open_session_is_409_and_saves_nothing(self):
        r = self.seller_api.post(SALES, self.payload, format='json')
        self.assertEqual((r.status_code, r.data['code']), (409, 'no_open_session'))
        self.assertEqual(Sale.objects.count(), 0)

    def test_the_sale_is_linked_to_the_users_session(self):
        s = self.session(self.seller)
        r = self.seller_api.post(SALES, self.payload, format='json')
        self.assertEqual((r.status_code, r.data['cash_session']), (201, s.pk))
        self.assertEqual(self.expected(s), D('200'))

    def test_an_idempotent_retry_does_not_need_a_session(self):
        s = self.session(self.seller)
        first = self.seller_api.post(SALES, {**self.payload, 'idempotency_key': 'abc'}, format='json')
        close_session(s, self.seller, D('200'))
        again = self.seller_api.post(SALES, {**self.payload, 'idempotency_key': 'abc'}, format='json')
        self.assertEqual((again.status_code, again.data['id']), (200, first.data['id']))
        # Una venta nueva (otra clave) sí lo necesita.
        self.assertEqual(self.seller_api.post(SALES, {**self.payload, 'idempotency_key': 'xyz'}, format='json').status_code, 409)

    def test_a_closed_session_does_not_accept_sales_even_if_it_was_resolved_before(self):
        s = self.session(self.seller)
        close_session(s, self.seller, D('0'))
        with self.assertRaises(Exception) as caught:
            create_sale(self.seller, [(self.a, 1)], CASH, cash_session=s)
        self.assertEqual(caught.exception.detail['code'], 'no_open_session')
        self.assertEqual(Sale.objects.count(), 0)

    def test_other_channels_sell_without_a_session(self):
        sale, _ = create_sale(None, [(self.a, 1)], QR)  # p. ej. una tienda online
        self.assertIsNone(sale.cash_session_id)

    def test_exchanges_need_a_session_but_the_preview_does_not(self):
        s = self.session(self.seller)
        sale = self.sell(s)
        item = sale.items.first()
        body = {'sale': sale.pk, 'returned_items': [{'sale_item': item.pk, 'quantity': 1}], 'new_items': [{'variant': self.dear.pk, 'quantity': 1}],
                'payment_method': CASH}
        close_session(s, self.seller, D('100'))
        self.assertEqual(self.seller_api.post(f'{EXCHANGES}preview/', body, format='json').status_code, 200)
        r = self.seller_api.post(EXCHANGES, body, format='json')
        self.assertEqual((r.status_code, r.data['code']), (409, 'no_open_session'))
        new = self.session(self.seller)
        r = self.seller_api.post(EXCHANGES, body, format='json')
        self.assertEqual((r.status_code, r.data['cash_session']), (201, new.pk))

    def test_sales_and_exchanges_filter_by_session(self):
        s1 = self.session(self.seller)
        mine = self.sell(s1)
        legacy, _ = create_sale(self.seller, [(self.a, 1)], CASH)
        ids = lambda params: {row['id'] for row in self.admin_api.get(SALES, params).data['results']}
        self.assertEqual(ids({'cash_session': s1.pk}), {mine.pk})
        self.assertEqual(ids({'cash_session': 'null'}), {legacy.pk})
        self.assertEqual(self.admin_api.get(SALES, {'cash_session': 'x'}).status_code, 400)


class MovementTests(CashFixtureMixin, TestCase):
    def post(self, session, api=None, **kw):
        body = {'session': session.pk, 'kind': 'egreso', 'reason': 'retiro', 'amount': '50.00', **kw}
        return (api or self.admin_api).post(MOVEMENTS, body, format='json')

    def test_the_admin_registers_and_the_expected_follows(self):
        s = self.session(self.seller, '500')
        r = self.post(s, note='Depósito del día')
        self.assertEqual((r.status_code, r.data['kind'], r.data['amount'], r.data['created_by']), (201, 'egreso', '50.00', self.admin.pk))
        self.assertEqual(self.expected(s), D('450'))
        self.assertEqual(self.post(s, kind='ingreso', reason='ingreso', amount='10').status_code, 201)
        self.assertEqual(self.expected(s), D('460'))

    def test_the_seller_can_not_register_or_list_movements(self):
        s = self.session(self.seller)
        self.assertEqual(self.post(s, api=self.seller_api).status_code, 403)
        self.assertEqual(self.seller_api.get(MOVEMENTS).status_code, 403)
        self.assertEqual(CashMovement.objects.count(), 0)

    def test_the_seller_sees_the_session_but_not_its_movements_list(self):
        s = self.session(self.seller)
        self.post(s)
        self.assertNotIn('movements', self.seller_api.get(f'{SESSIONS}{s.pk}/').data)
        self.assertEqual(len(self.admin_api.get(f'{SESSIONS}{s.pk}/').data['movements']), 1)

    def test_validation(self):
        s = self.session(self.seller)
        for kw in (
            {'amount': '0'}, {'amount': '-5'},
            {'kind': 'ingreso', 'reason': 'retiro'},  # el retiro es un egreso
            {'kind': 'egreso', 'reason': 'ingreso'},  # el ingreso es un ingreso
            {'reason': 'otro'},  # sin nota
            {'reason': 'inventado'},
        ):
            with self.subTest(kw=kw):
                self.assertEqual(self.post(s, **kw).status_code, 400)
        self.assertEqual(self.post(s, reason='otro', note='Cambio para la caja').status_code, 201)
        self.assertEqual(self.post(s, kind='ingreso', reason='otro', note='Sobrante').status_code, 201)

    def test_a_closed_session_does_not_accept_movements(self):
        s = self.session(self.seller)
        close_session(s, self.seller, D('0'))
        r = self.post(s)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(CashMovement.objects.count(), 0)

    def test_filters(self):
        s = self.session(self.seller)
        self.post(s)
        self.post(s, kind='ingreso', reason='ingreso', amount='5')
        rows = self.admin_api.get(MOVEMENTS, {'session': s.pk, 'kind': 'ingreso'}).data['results']
        self.assertEqual([row['reason'] for row in rows], ['ingreso'])


class VoidRulesTests(CashFixtureMixin, TestCase):
    """Reglas de turno al anular (ver `sales.services._void_cash_session`)."""

    def void(self, api, sale, kind='sales'):
        return api.post(f'/api/{kind}/{sale.pk}/void/', {'reason': 'Error de carga'}, format='json')

    def test_the_seller_can_not_void_what_is_outside_their_open_session(self):
        old = self.session(self.seller)
        closed_sale = self.sell(old)
        close_session(old, self.seller, D('100'))
        self.session(self.seller)
        legacy, _ = create_sale(self.seller, [(self.a, 1)], CASH)
        theirs = self.sell(self.session(self.other_seller))
        for sale in (closed_sale, legacy, theirs):
            with self.subTest(sale=sale.pk):
                self.assertEqual(self.void(self.seller_api, sale).status_code, 403)
                self.assertEqual(Sale.objects.get(pk=sale.pk).status, 'completada')

    def test_the_admin_voiding_a_closed_cash_sale_needs_their_own_open_session(self):
        s = self.session(self.seller)
        sale = self.sell(s)
        close_session(s, self.seller, D('100'))
        r = self.void(self.admin_api, sale)
        self.assertEqual((r.status_code, r.data['code']), (409, 'no_open_session'))
        self.assertEqual(Sale.objects.get(pk=sale.pk).status, 'completada')  # nada a medias
        mine = self.session(self.admin)
        self.assertEqual(self.void(self.admin_api, sale).status_code, 200)
        voided = Sale.objects.get(pk=sale.pk)
        self.assertEqual((voided.status, voided.void_cash_session_id), ('anulada', mine.pk))
        self.assertEqual(self.expected(mine), D('-100'))
        voids = self.admin_api.get(f'{SESSIONS}{mine.pk}/').data['voids']
        self.assertEqual([(v['type'], v['id'], v['amount']) for v in voids], [('sale', sale.pk, '100.00')])

    def test_a_correction_nets_to_zero_when_the_admin_voids_and_registers_again(self):
        s = self.session(self.seller)
        wrong = self.sell(s)
        close_session(s, self.seller, D('100'))
        mine = self.session(self.admin)
        self.void(self.admin_api, wrong)
        self.sell(mine)  # la venta bien cargada
        self.assertEqual(self.expected(mine), D('0'))
        closed = close_session(mine, self.admin, D('0'))
        self.assertEqual((closed.expected_cash, closed.difference), (D('0'), D('0')))

    def test_voiding_something_that_is_not_cash_needs_no_session(self):
        s = self.session(self.seller)
        sale = self.sell(s, method=QR)
        close_session(s, self.seller, D('0'))
        self.assertEqual(self.void(self.admin_api, sale).status_code, 200)
        self.assertIsNone(Sale.objects.get(pk=sale.pk).void_cash_session_id)

    def test_voiding_legacy_or_someone_elses_open_session_subtracts_nothing(self):
        legacy, _ = create_sale(self.seller, [(self.a, 1)], CASH)
        self.assertEqual(self.void(self.admin_api, legacy).status_code, 200)  # sin turno propio: no hace falta
        s = self.session(self.seller)
        sale = self.sell(s)
        self.assertEqual(self.void(self.admin_api, sale).status_code, 200)
        self.assertIsNone(Sale.objects.get(pk=sale.pk).void_cash_session_id)
        self.assertEqual(self.expected(s), D('0'))  # la anulada dejó de contar en el turno abierto

    def test_the_seller_voids_an_exchange_of_their_session_and_the_expected_drops(self):
        s = self.session(self.seller)
        sale = self.sell(s)
        ex = self.exchange(s, sale)  # +50
        self.assertEqual(self.expected(s), D('150'))
        self.assertEqual(self.void(self.seller_api, ex, 'exchanges').status_code, 200)
        self.assertEqual(self.expected(s), D('100'))

    def test_voiding_a_cash_exchange_of_a_closed_session_subtracts_from_the_admin_session(self):
        s = self.session(self.seller)
        sale = self.sell(s)
        ex = self.exchange(s, sale)  # +50 en efectivo
        close_session(s, self.seller, D('150'))
        self.assertEqual(self.void(self.seller_api, ex, 'exchanges').status_code, 403)
        self.assertEqual(self.void(self.admin_api, ex, 'exchanges').status_code, 409)
        mine = self.session(self.admin)
        self.assertEqual(self.void(self.admin_api, ex, 'exchanges').status_code, 200)
        self.assertEqual(Exchange.objects.get(pk=ex.pk).void_cash_session_id, mine.pk)
        self.assertEqual(self.expected(mine), D('-50'))

    def test_an_exchange_without_difference_moves_no_cash(self):
        s = self.session(self.seller)
        sale = self.sell(s)
        ex = self.exchange(s, sale, new=[(self.b, 1)])  # $100 por $100: sin diferencia ni pago
        close_session(s, self.seller, D('100'))
        self.assertEqual(self.void(self.admin_api, ex, 'exchanges').status_code, 200)  # sin turno propio
        self.assertIsNone(Exchange.objects.get(pk=ex.pk).void_cash_session_id)
