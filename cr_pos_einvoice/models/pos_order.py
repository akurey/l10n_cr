from odoo import models


class PosOrder(models.Model):
    _inherit = 'pos.order'

    def _get_invoice_post_context(self):
        return {**super()._get_invoice_post_context(), 'cr_pos_einvoice': True}

    def _cr_hacienda_payment_method(self):
        """How the document says the sale was paid: the method that received the largest amount, once the change
        is taken out of the cash it came from. What stays on the customer's account has not been paid: a sale
        entirely on account reports the customer's usual method, or a bank transfer."""
        received = self.payment_ids.filtered(lambda p: p.payment_method_id.type != 'pay_later')
        net = {method: abs(sum(payments.mapped('amount')))
               for method, payments in received.grouped('payment_method_id').items()}
        if net:
            return max(net, key=net.get)._cr_hacienda_payment_method()
        return (self.payment_ids.payment_method_id[:1].cr_payment_method_id
                or self.partner_id.payment_methods_id
                or self.env.ref('cr_electronic_invoice.PaymentMethods_4'))

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        if self.payment_ids and self.company_id._cr_pos_issues_electronic_documents():
            vals['payment_methods_id'] = self._cr_hacienda_payment_method().id
        return vals

    def _generate_pos_order_invoice(self):
        # the customer gets the email when Hacienda accepts the document, with its XML: not the bare PDF now
        order = self
        if self.company_id._cr_pos_issues_electronic_documents():
            order = self.with_context(generate_pdf=False)
        return super(PosOrder, order)._generate_pos_order_invoice()
