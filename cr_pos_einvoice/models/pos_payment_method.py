from odoo import fields, models


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    cr_payment_method_id = fields.Many2one(
        'payment.methods', string='Hacienda Payment Method',
        help="How electronic documents report this payment. Left empty: cash for a cash journal, card for a "
             "payment terminal, bank transfer otherwise.")

    def _cr_hacienda_payment_method(self):
        self.ensure_one()
        if self.cr_payment_method_id:
            return self.cr_payment_method_id
        # a card gives VAT back on some sales: it is only assumed for a terminal
        number = '1' if self.is_cash_count else '2' if self.use_payment_terminal else '4'
        return self.env.ref('cr_electronic_invoice.PaymentMethods_' + number)
