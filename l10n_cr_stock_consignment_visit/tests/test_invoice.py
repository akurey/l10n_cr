from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestInvoiceOfAVisit(TransactionCase):

    def test_a_customer_without_identification_keeps_the_invoice_pending(self):
        customer = self.env['res.partner'].create({
            'name': "Without identification", 'is_company': True,
            'property_payment_term_id': self.env.ref('account.account_payment_term_immediate').id})
        visit = self.env['stock.consignment.visit']
        self.assertEqual(len(visit._vdd_invoice_missing(customer)), 1)
        customer.vat = '3101123456'
        self.assertEqual(visit._vdd_invoice_missing(customer), [])
