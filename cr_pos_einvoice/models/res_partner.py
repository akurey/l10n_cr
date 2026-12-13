from odoo import api, models
from odoo.exceptions import UserError


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def _cr_is_final_consumer(self):
        consumer = self.env.ref('cr_pos_einvoice.partner_final_consumer', raise_if_not_found=False)
        return bool(consumer) and consumer in self

    @api.ondelete(at_uninstall=False)
    def _unlink_except_cr_final_consumer(self):
        if self._cr_is_final_consumer():
            raise UserError(self.env._("The point of sale needs this contact for the sales without a customer."))

    def write(self, vals):
        # with an identification it would get invoices, and with an email every anonymous ticket
        if any(vals.get(name) for name in ('vat', 'identification_id', 'email')) and self._cr_is_final_consumer():
            raise UserError(self.env._("The contact of the sales without a customer has no identification and no email."))
        return super().write(vals)
