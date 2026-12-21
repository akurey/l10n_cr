from odoo import api, fields, models


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    cr_payment_method_id = fields.Many2one(
        'payment.methods', string='Hacienda Payment Method',
        help="How electronic documents report this payment. Left empty: cash for a cash journal, card for a "
             "payment terminal, bank transfer otherwise.")
    cr_unique_reference = fields.Boolean(
        string='Unique Reference Required', compute='_compute_cr_unique_reference', store=True, readonly=False,
        help="The till asks for the reference number of each payment and refuses one that already paid another sale. "
             "Set for SINPE Móvil; enable it for transfers as well if wanted.")

    @api.depends('cr_payment_method_id')
    def _compute_cr_unique_reference(self):
        sinpe = self.env.ref('cr_electronic_invoice.PaymentMethods_6', raise_if_not_found=False)
        for method in self:
            method.cr_unique_reference = bool(sinpe) and method.cr_payment_method_id == sinpe

    @api.model
    def _load_pos_data_fields(self, config):
        return super()._load_pos_data_fields(config) + ['cr_unique_reference']

    def _cr_hacienda_payment_method(self):
        self.ensure_one()
        if self.cr_payment_method_id:
            return self.cr_payment_method_id
        # a card gives VAT back on some sales: it is only assumed for a terminal
        number = '1' if self.is_cash_count else '2' if self.use_payment_terminal else '4'
        return self.env.ref('cr_electronic_invoice.PaymentMethods_' + number)
