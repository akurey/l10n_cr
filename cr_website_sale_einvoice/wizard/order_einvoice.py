import json

from odoo import _, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import single_email_re

ID_TYPES = [('01', "Cédula física"), ('02', "Cédula jurídica"), ('03', "DIMEX"), ('04', "NITE")]
# The invoice data belongs to the order: the customer's account keeps no identification number.


class CrOrderEinvoice(models.TransientModel):
    _name = 'cr.order.einvoice'
    _description = 'Electronic Invoice or Ticket of an Order'

    order_id = fields.Many2one('sale.order', required=True, ondelete='cascade')
    document = fields.Selection(
        [('ticket', "Electronic ticket"), ('invoice', "Electronic invoice")], required=True, default='ticket')
    id_type = fields.Selection(ID_TYPES, string="Identification Type", default='01')
    id_number = fields.Char(string="Identification Number")
    email = fields.Char(string="E-mail to Receive the Invoice")
    receiver_name = fields.Char(string="Name to Invoice")
    activity_id = fields.Many2one('economic.activity', string="Economic Activity",
                                  domain="[('id', 'in', available_activity_ids)]")
    available_activity_ids = fields.Many2many('economic.activity')
    lookup_json = fields.Text()
    looked_up = fields.Boolean()

    def default_get(self, fields_list):
        """Starts from what the order already says: ticket, or the invoice data that was asked for."""
        values = super().default_get(fields_list)
        # sudo: identification types are accounting records; salespeople only read the code of the order's receptor.
        order = self.env['sale.order'].sudo().browse(values.get('order_id') or self.env.context.get('default_order_id'))
        receptor = order.cr_einvoice_requested and order.cr_einvoice_partner_id
        if receptor:
            values.update(document='invoice', id_number=receptor.vat, id_type=receptor.identification_id.code or '01',
                          email=receptor.email)
        return values

    def _check_salesman(self):
        if not self.env.user.has_group('sales_team.group_sale_salesman'):
            raise AccessError(_("Only the sales team can set the electronic invoice data of an order."))

    def _partner_sudo(self):
        # sudo: salespeople work with customers' billing data without accounting rights, as the website does.
        return self.order_id.partner_invoice_id.commercial_partner_id.sudo()

    def _reopen(self):
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id, 'view_mode': 'form',
                'target': 'new'}

    def action_lookup(self):
        """Ask Hacienda who the number belongs to: its name and economic activities fill the form."""
        self.ensure_one()
        self._check_salesman()
        partner = self._partner_sudo()
        number = partner._cr_check_own_identification(self.id_type, self.id_number, third_party=True)
        lookup = partner._cr_hacienda_lookup(number)
        values = {'id_number': number, 'looked_up': True,
                  'lookup_json': lookup and json.dumps(dict(lookup, number=number)),
                  'receiver_name': lookup and lookup['name'], 'available_activity_ids': [(5, 0, 0)],
                  'activity_id': False}
        if lookup:
            activities = self.env['economic.activity'].sudo()._from_hacienda(lookup['activities'])
            values.update(available_activity_ids=[(6, 0, activities.ids)], activity_id=activities[:1].id)
        self.write(values)
        return self._reopen()

    def _cr_looked_up(self, number):
        """Hacienda's answer, only while it is the one for the number and type on the form."""
        lookup = self.lookup_json and json.loads(self.lookup_json) or None
        if lookup and (lookup.get('number') != number or lookup.get('id_code') not in (False, None, '', self.id_type)):
            raise UserError(_("The identification changed or its type is another: look it up in Hacienda again."))
        return lookup

    def action_save(self):
        """Ticket, or an invoice to the identification typed now, before the order is confirmed (the invoice is
        issued when it is)."""
        self.ensure_one()
        self._check_salesman()
        order = self.order_id
        issued = order._cr_live_invoices().filtered(lambda move: move.state == 'posted')
        # Only a ticket can still be replaced by an invoice (credit note and new invoice); nothing else once issued.
        if issued and (self.document == 'ticket' or issued.filtered(lambda move: move.tipo_documento == 'FE')):
            raise UserError(_("Order %s is already invoiced: only a ticket can be replaced by an invoice.", order.name))
        if self.document == 'ticket':
            order.write({'cr_einvoice_requested': False, 'cr_einvoice_choice_made': True,
                         'cr_einvoice_partner_id': False})
            order.message_post(body=_("Electronic ticket (no invoice requested)."))
            return {'type': 'ir.actions.act_window_close'}
        if not self.looked_up:
            raise UserError(_("Look the identification up in Hacienda first (button below)."))
        partner = self._partner_sudo()
        number = partner._cr_check_own_identification(self.id_type, self.id_number, third_party=True)
        lookup = self._cr_looked_up(number)
        name = (self.receiver_name or '').strip()
        if not lookup and not name:
            raise UserError(_("Hacienda did not answer: write the name to invoice."))
        email = (self.email or partner.email or '').strip()
        if not single_email_re.match(email):
            raise UserError(_("Write the e-mail address where the invoice is received."))
        receptor = partner._cr_third_party_receptor(self.id_type, number, email, lookup=lookup,
                                                    activity_code=self.activity_id.code)
        if not lookup:
            receptor.name = name
        order.write({'cr_einvoice_requested': True, 'cr_einvoice_choice_made': True,
                     'cr_einvoice_partner_id': receptor.id})
        order.message_post(body=_("Electronic invoice for %(name)s (ID %(id)s***).", name=receptor.name, id=number[:3]))
        if issued:
            order._cr_replace_ticket_with_invoice()
        return {'type': 'ir.actions.act_window_close'}
