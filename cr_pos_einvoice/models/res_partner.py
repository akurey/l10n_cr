import re

from odoo import api, models
from odoo.addons.cr_electronic_invoice.models.identification import clean_identification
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

    @api.onchange('vat')
    def _onchange_cr_pos_vat(self):
        """In the till, the customer's name and activity come from Hacienda with the identification number."""
        if not (self.env.context.get('cr_pos_lookup') and self.env.company._cr_pos_issues_electronic_documents()):
            return None
        typed = re.sub(r'[^0-9A-Za-z]', '', self.vat or '')
        number = clean_identification(self.vat)
        if self._origin and clean_identification(self._origin.vat) != number:
            # they are of the number the customer had
            self.activity_id = self.economic_activities_ids = False
        # a passport or a foreign number is not in Hacienda's registry
        if not (typed[:1].isdigit() and 9 <= len(number) <= 12) or self.identification_id.code == '05':
            return None
        types = self.env['identification.type']
        answer = self._cr_hacienda_lookup(number)
        if not answer:
            lengths = {'01': (9,), '02': (10,), '03': (11, 12), '04': (10,)}
            if len(number) not in lengths.get(self.identification_id.code, ()):
                # only when the number leaves no doubt; otherwise the cashier chooses it
                code = '01' if len(number) == 9 else '02' if len(number) == 10 and number[0] == '3' else None
                self.identification_id = code and types.search([('code', '=', code)], limit=1)
            return {'warning': {
                'title': self.env._("No answer from Hacienda"),
                'message': self.env._("Hacienda did not answer or does not know this number. Check the name and "
                                      "the identification type, and continue with the sale."),
            }}
        self.identification_id = types.search([('code', '=', answer['id_code'])], limit=1) or self.identification_id
        self.vat = number
        self.name = answer['name'] or self.name
        # a cashier cannot create activities: these ones are what Hacienda answered
        activities = self.env['economic.activity'].sudo()._from_hacienda(answer['activities']).sudo(False)
        self.economic_activities_ids = activities
        self.activity_id = activities[:1]
        return None
