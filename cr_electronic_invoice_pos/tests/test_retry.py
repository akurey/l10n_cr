import base64
from unittest.mock import patch

from odoo.addons.cr_electronic_invoice.models import api_facturae
from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import CrPosCase

ACCEPTED_FOR_PROCESSING = {'status': 202, 'text': ''}
ACTIVITY = 'cr_electronic_invoice_pos.mail_activity_einvoice_issue_pos'


@tagged('post_install', '-at_install')
class TestRetry(CrPosCase):
    """A till order Hacienda did not get is sent again, once, and someone is told when it keeps failing."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.responsible = cls.env.user
        cls.company_data['company'].write({
            'einvoice_issue_user_id': cls.responsible.id, 'einvoice_issue_email': 'problemas@example.com'})

    def _send(self, *answers):
        """The till's cron, with Hacienda's answers faked; returns the fake of the send."""
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token de prueba'), \
                patch.object(api_facturae, 'send_xml_fe', side_effect=list(answers)) as send:
            self.env['pos.order']._validahacienda_pos(20)
        self.env.invalidate_all()
        return send

    def _retry(self, order, query, *answers):
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token de prueba'), \
                patch.object(api_facturae, 'consulta_clave', return_value=query), \
                patch.object(api_facturae, 'send_xml_fe', side_effect=list(answers)) as send:
            order.action_cr_einvoice_retry()
        self.env.invalidate_all()
        return send

    def _failed_sale(self):
        sale = self._sell(1, self.customer)
        sale.error_count = 9
        self._send(api_facturae.HaciendaUnavailable("sin señal"))
        self.assertEqual(sale.state_tributacion, 'error')
        return sale

    def _alerts(self, order):
        return order.activity_ids.filtered(lambda a: a.activity_type_id == self.env.ref(ACTIVITY))

    def test_hacienda_down_keeps_the_orders_in_the_queue(self):
        first, second = self._sell(1, self.customer), self._sell(2, self.customer)
        send = self._send(api_facturae.HaciendaUnavailable("sin señal"))
        self.assertEqual(send.call_count, 1, "the second order does not wait for another timeout")
        self.assertFalse(first.state_tributacion)
        self.assertEqual(first.error_count, 1)
        self.assertTrue(first.xml_comprobante)
        self.assertFalse(second.state_tributacion)
        signed = first.xml_comprobante
        self._send(ACCEPTED_FOR_PROCESSING, ACCEPTED_FOR_PROCESSING)
        self.assertEqual(first.state_tributacion, 'procesando')
        self.assertEqual(first.error_count, 0, "the attempts to send do not count against the answer")
        self.assertEqual(first.xml_comprobante, signed, "the same document is sent, not another one")
        self.assertEqual(second.state_tributacion, 'procesando')

    def test_the_xml_of_an_order_with_an_exempt_position_declares_no_tax(self):
        company = self.company_data['company']
        positions = self.env['account.fiscal.position']
        positions._cr_ensure_positions(company)
        exempt = positions.with_context(lang='en_US').search([('company_id', '=', company.id), ('name', '=', 'Exempt')])
        self.assertTrue(exempt)
        order = self._sell(1, self.customer)
        order.fiscal_position_id = exempt
        self._send(ACCEPTED_FOR_PROCESSING)
        xml = base64.b64decode(order.xml_comprobante).decode()
        self.assertIn('<TotalExento>', xml)

    def test_a_user_without_accounting_rights_cannot_send_again(self):
        sale = self._failed_sale()
        user = self.env['res.users'].create({
            'name': "Cajero sin contabilidad", 'login': 'cajero_sin_conta',
            'group_ids': [Command.set(self.env.ref('base.group_user').ids)]})
        with self.assertRaises(AccessError):
            sale.with_user(user).sudo().with_env(self.env(user=user)).action_cr_einvoice_retry()

    def test_a_certificate_that_cannot_sign_leaves_the_orders_queued_and_tells_once(self):
        first, second = self._sell(1, self.customer), self._sell(2, self.customer)
        self.company_data['company'].frm_pin = '0000'
        self._send().assert_not_called()
        self._send().assert_not_called()
        self.assertFalse(first.state_tributacion)
        self.assertFalse(second.state_tributacion)
        self.assertEqual(len(self._alerts(first)), 1)
        self.assertFalse(self._alerts(second))
        self.assertEqual(self.env['mail.mail'].search_count([('email_to', '=', 'problemas@example.com')]), 1)

    def test_retry_by_an_invoicing_user_signs_the_document(self):
        sale = self._failed_sale()
        sale.xml_comprobante = False
        user = self.env['res.users'].create({
            'name': "Facturación de prueba", 'login': 'facturacion-de-prueba',
            'company_id': sale.company_id.id, 'company_ids': [Command.set(sale.company_id.ids)],
            'group_ids': [Command.set((self.env.ref('account.group_account_invoice')
                                       | self.env.ref('point_of_sale.group_pos_user')).ids)]})
        self._retry(sale.with_user(user), {'status': 400, 'ind-estado': 'error'}, ACCEPTED_FOR_PROCESSING)
        self.assertEqual(sale.state_tributacion, 'procesando')
        self.assertTrue(sale.xml_comprobante)

    def test_an_order_that_keeps_failing_is_left_in_error_and_someone_is_told(self):
        sale = self._failed_sale()
        self.assertEqual(self._alerts(sale).user_id, self.responsible)
        self.assertEqual(self.env['mail.mail'].search_count(
            [('model', '=', 'pos.order'), ('res_id', '=', sale.id), ('email_to', '=', 'problemas@example.com')]), 1)
        sale.state_tributacion = 'error'
        self.assertEqual(len(self._alerts(sale)), 1)
        sale.state_tributacion = 'aceptado'
        self.assertFalse(self._alerts(sale))

    def test_an_order_that_cannot_be_built_does_not_stop_the_others(self):
        first, second = self._sell(1, self.customer), self._sell(2, self.customer)
        built = api_facturae.gen_xml_v4_4

        def build(order, *args):
            if order == first:
                raise UserError("dato incompleto")
            return built(order, *args)

        with patch.object(api_facturae, 'gen_xml_v4_4', side_effect=build):
            self._send(ACCEPTED_FOR_PROCESSING)
        self.assertEqual(first.state_tributacion, 'error')
        self.assertTrue(first.message_ids.filtered(lambda m: 'dato incompleto' in (m.body or '')))
        self.assertTrue(self._alerts(first))
        self.assertEqual(second.state_tributacion, 'procesando')

    def test_retry_of_a_document_hacienda_has_does_not_send_it_again(self):
        sale = self._failed_sale()
        signed = sale.xml_comprobante
        send = self._retry(sale, {'status': 200, 'ind-estado': 'procesando'})
        send.assert_not_called()
        self.assertEqual(sale.state_tributacion, 'procesando')
        self.assertEqual(sale.xml_comprobante, signed)

    def test_retry_of_a_document_hacienda_never_got_sends_it_once_with_its_key(self):
        sale = self._failed_sale()
        key = sale.number_electronic
        send = self._retry(sale, {'status': 400, 'ind-estado': 'error'}, ACCEPTED_FOR_PROCESSING)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(sale.number_electronic, key)
        self.assertEqual(sale.state_tributacion, 'procesando')
        self._retry(sale, {'status': 400, 'ind-estado': 'error'}).assert_not_called()

    def test_retry_changes_nothing_when_hacienda_cannot_be_queried(self):
        sale = self._failed_sale()
        with self.assertRaises(UserError):
            self._retry(sale, {'status': 503, 'text': ''})
        self.assertEqual(sale.state_tributacion, 'error')

    def test_retry_that_fails_again_goes_back_to_the_queue(self):
        sale = self._failed_sale()
        self._retry(sale, {'status': 400, 'ind-estado': 'error'}, api_facturae.HaciendaUnavailable("sin señal"))
        self.assertFalse(sale.state_tributacion)
        self.assertEqual(sale.error_count, 1)
