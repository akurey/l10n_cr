from unittest.mock import patch

from odoo import Command, api
from odoo.addons.account.tests.common import AccountTestInvoicingHttpCommon
from odoo.tests import tagged

from .common import skip_when_till_rules_replaced


@tagged('post_install', '-at_install')
class TestPosPaymentReferenceTour(AccountTestInvoicingHttpCommon):
    """The till on a phone asks for the SINPE reference and refuses a repeated one."""
    touch_enabled = True

    def setUp(self):
        super().setUp()
        skip_when_till_rules_replaced(self.env)

    def _run_tour(self, size):
        self.browser_size = size
        self.env.user.group_ids |= self.env.ref('point_of_sale.group_pos_manager')
        # the tour finds buttons and dialogs by their source text, and a database may not have English active
        self.env['res.lang']._activate_lang('en_US')
        self.env.user.lang = 'en_US'
        self.env['product.product'].create(
            {'name': "Producto con referencia", 'available_in_pos': True, 'list_price': 1000, 'taxes_id': False})
        sinpe = self.env['pos.payment.method'].create(
            {'name': "SINPE de prueba", 'journal_id': self.company_data['default_journal_bank'].id,
             'cr_payment_method_id': self.env.ref('cr_electronic_invoice.PaymentMethods_6').id})
        config = self.env['pos.config'].create(
            {'name': "Caja de prueba", 'payment_method_ids': [Command.set(sinpe.ids)]})
        self.start_tour('/pos/ui/%d' % config.id, 'cr_pos_einvoice_payment_reference', login=self.env.user.login)
        payments = self.env['pos.payment'].search([('payment_method_id', '=', sinpe.id)], order='id')
        self.assertEqual(payments.mapped('payment_ref_no'), ['SINPE123', 'SINPE124'])

    def test_the_till_opens_the_customer_with_the_lookup(self):
        self.env.user.group_ids |= self.env.ref('point_of_sale.group_pos_manager')
        self.env['res.lang']._activate_lang('en_US')
        self.env.user.lang = 'en_US'
        config = self.env['pos.config'].create({'name': "Caja de prueba"})
        self.start_tour('/pos/ui/%d' % config.id, 'cr_pos_einvoice_customer_lookup', login=self.env.user.login)

    def test_the_till_names_a_sale_charged_without_signal(self):
        self.env.user.group_ids |= self.env.ref('point_of_sale.group_pos_manager')
        self.env['res.lang']._activate_lang('en_US')
        self.env.user.lang = 'en_US'
        self.env['product.product'].create(
            {'name': "Producto sin señal", 'available_in_pos': True, 'list_price': 1000, 'taxes_id': False})
        cash = self.env['pos.payment.method'].create(
            {'name': "Efectivo de prueba", 'journal_id': self.company_data['default_journal_cash'].id})
        config = self.env['pos.config'].create(
            {'name': "Caja de prueba", 'payment_method_ids': [Command.set(cash.ids)]})
        named = []
        PosOrder = type(self.env['pos.order'])
        sync = PosOrder.sync_from_ui

        def spy(records, orders):
            named.extend(records.env.context.get('cr_no_signal') or ())
            return sync(records, orders)

        with patch.object(PosOrder, 'sync_from_ui', api.model(spy)):
            self.start_tour('/pos/ui/%d' % config.id, 'cr_pos_einvoice_offline_sale', login=self.env.user.login)
        order = self.env['pos.order'].search([('config_id', '=', config.id)])
        self.assertEqual(named[:1], order.mapped('uuid'), "the server is told the sale had no signal")
        self.assertEqual(self.env['pos.order'].search([('config_id', '=', config.id)]).mapped('state'), ['paid'])

    def test_repeated_reference_on_a_phone(self):
        self._run_tour('390x844')

    def test_repeated_reference_on_a_small_phone(self):
        self._run_tour('360x780')
