from odoo import fields, models


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    cr_payment_method_id = fields.Many2one(
        'payment.methods', string='Hacienda Payment Method',
        help="How electronic documents report this payment. Left empty: cash for a cash journal, card otherwise.")

    def _cr_hacienda_payment_method(self):
        self.ensure_one()
        if self.cr_payment_method_id:
            return self.cr_payment_method_id
        number = '1' if self.is_cash_count else '2'
        return self.env.ref('cr_electronic_invoice.PaymentMethods_' + number)
