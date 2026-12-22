from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestOrderEinvoiceWizard(TransactionCase):

    def setUp(self):
        super().setUp()
        self.order = self.env['sale.order'].create({'partner_id': self.env['res.partner'].create({'name': 'Cliente'}).id})

    def test_ticket_is_the_default_and_clears_the_invoice_request(self):
        self.order.cr_einvoice_requested = True
        wizard = self.env['cr.order.einvoice'].create({'order_id': self.order.id, 'document': 'ticket'})
        wizard.action_save()
        self.assertFalse(self.order.cr_einvoice_requested or self.order.cr_einvoice_partner_id)
        self.assertTrue(self.order.cr_einvoice_choice_made)

    def test_an_invoice_needs_the_hacienda_lookup_first(self):
        wizard = self.env['cr.order.einvoice'].create(
            {'order_id': self.order.id, 'document': 'invoice', 'id_type': '01', 'id_number': '112340567'})
        with self.assertRaisesRegex(UserError, 'Look the identification up'):
            wizard.action_save()

    def test_a_draft_order_has_no_live_invoices(self):
        self.assertFalse(self.order._cr_live_invoices())
