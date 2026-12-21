from odoo import _, api, models
from odoo.exceptions import ValidationError
from odoo.tools.sql import escape_psql


class PosPayment(models.Model):
    _inherit = 'pos.payment'

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('payment_ref_no'):
                vals['payment_ref_no'] = vals['payment_ref_no'].strip()
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('payment_ref_no'):
            vals = dict(vals, payment_ref_no=vals['payment_ref_no'].strip())
        return super().write(vals)

    def _cr_payment_with_reference(self, company, reference):
        """The payments received in the company with that reference, on any method where each one is unique:
        two SINPE methods are numbered by the same bank."""
        return self.sudo().search([
            ('company_id', '=', company.id), ('payment_method_id.cr_unique_reference', '=', True),
            ('payment_ref_no', '=ilike', escape_psql(reference)), ('amount', '>', 0),
            ('pos_order_id.state', '!=', 'cancel')])

    @api.constrains('payment_ref_no', 'payment_method_id', 'amount')
    def _check_cr_unique_reference(self):
        for payment in self:
            reference = payment.payment_ref_no
            if not reference or payment.amount <= 0 or not payment.payment_method_id.cr_unique_reference:
                continue
            other = self._cr_payment_with_reference(payment.company_id, reference) - payment
            if not other:
                continue
            message = _("The reference %(reference)s already paid %(order)s.",
                        reference=reference, order=other[0].pos_order_id.display_name)
            if not self.env.context.get('cr_from_till'):
                raise ValidationError(message)
            # the customer already paid: refusing here would hold the sale in the till without its document
            payment.pos_order_id.message_post(body=_("%s Check both payments in the bank.", message))

    @api.model
    def cr_reference_used(self, method_id, reference, order_uuid=False):
        """The sale that already used this reference, or False. The till asks before it takes the payment."""
        self.env['pos.order'].check_access('create')
        method = self.env['pos.payment.method'].browse(method_id)
        reference = (reference or '').strip()
        if not reference or method.company_id not in self.env.companies or not method.cr_unique_reference:
            return False
        payment = self._cr_payment_with_reference(method.company_id, reference).filtered(
            lambda p: p.pos_order_id.uuid != order_uuid)[:1]
        return payment.pos_order_id.display_name if payment else False
