from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingHttpCommon
from odoo.tests import tagged


@tagged('post_install', '-at_install')
class TestPosPaymentReferenceTour(AccountTestInvoicingHttpCommon):
    """The till on a phone asks for the SINPE reference and refuses a repeated one."""
    touch_enabled = True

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

    def test_repeated_reference_on_a_phone(self):
        self._run_tour('390x844')

    def test_repeated_reference_on_a_small_phone(self):
        self._run_tour('360x780')
