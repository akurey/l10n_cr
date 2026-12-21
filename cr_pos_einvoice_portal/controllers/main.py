from odoo import _, http
from odoo.exceptions import UserError
from odoo.http import request
from odoo.tools import email_normalize, single_email_re

from odoo.addons.point_of_sale.controllers.main import PosController
from odoo.addons.cr_electronic_invoice.models.identification import LEGAL_ID_CODE, clean_identification
from odoo.addons.cr_website_sale_einvoice.controllers.main import _lookup_allowed
from odoo.addons.cr_website_sale_einvoice.models.res_partner import THIRD_PARTY_ID_TYPES

# Hacienda's answer while the customer chooses which of the economic activities goes on the invoice
PENDING_KEY = 'cr_pos_ticket_pending'


class CrPosTicketController(PosController):

    @http.route()
    def show_ticket_validation_screen(self, access_token='', **kwargs):
        """A sale with an electronic ticket already has its document, which the standard page would just show:
        offer the invoice first."""
        order = access_token and request.env['pos.order'].sudo().search([('access_token', '=', access_token)])
        if not order or not order._cr_has_electronic_ticket():
            return super().show_ticket_validation_screen(access_token=access_token, **kwargs)
        order = order.with_company(order.company_id).with_context(allowed_company_ids=order.company_id.ids)
        user_partner = request.env['res.partner']
        if not request.env.user._is_public():
            user_partner = request.env.user.partner_id.commercial_partner_id.sudo()
        values = {
            'identification_type': user_partner.identification_id.code or '01',
            'vat': user_partner.vat or '', 'name': user_partner.name or '',
            # the customer's address first: a contact of a company keeps the company as receptor
            'email': (user_partner.email_normalized or request.env.user.email_normalized or '') if user_partner else '',
        }
        error = order._cr_ticket_invoice_blocker()
        lookup = None
        if not error and request.httprequest.method == 'POST':
            values.update({key: (kwargs.get(key) or '').strip() for key in values})
            try:
                # a receptor is only kept together with its invoice
                with request.env.cr.savepoint():
                    partner, lookup = self._cr_ticket_receptor(order, user_partner, values, kwargs.get('activity'))
                    invoice = partner and order._cr_invoice_ticket(partner)
                if invoice:
                    request.session.pop(PENDING_KEY, None)
                    return request.redirect('/my/invoices/%s?access_token=%s' % (
                        invoice.id, invoice._portal_ensure_token()))
            except UserError as exception:
                error = exception.args[0]
        ticket = order.account_move
        return request.render('cr_pos_einvoice_portal.ticket_invoice', {
            'order': order,
            'values': values,
            'error': error,
            'blocked': bool(order._cr_ticket_invoice_blocker()),
            'lookup': lookup,
            'id_types': request.env['identification.type'].sudo().search(
                [('code', 'in', THIRD_PARTY_ID_TYPES)], order='code'),
            'ticket_url': '/my/invoices/%s?access_token=%s' % (ticket.id, ticket._portal_ensure_token()),
        })

    def _cr_ticket_receptor(self, order, user_partner, values, activity_code):
        """The partner the invoice goes to, from what the customer typed. Returns (partner, lookup); without a
        partner, Hacienda lists several activities and the form has to ask which one.

        An existing partner is only used as it is when it is the signed-in customer's own, and nobody else's is
        ever changed: the link is open to anyone who holds the receipt."""
        id_code = values['identification_type']
        if id_code not in THIRD_PARTY_ID_TYPES:
            raise UserError(_("Choose the identification type."))
        Partner = request.env['res.partner'].sudo().with_company(order.company_id)
        number = Partner._cr_check_own_identification(id_code, values['vat'], third_party=True)
        if not single_email_re.match(values['email']):
            raise UserError(_("Write the e-mail address where you receive the invoice."))
        # another e-mail address goes to a receptor of their own, which keeps it
        if (user_partner and user_partner.identification_id.code == id_code
                and clean_identification(user_partner.vat or '', id_code) == number
                and user_partner.email_normalized == email_normalize(values['email'])):
            return user_partner, None
        pending = request.session.get(PENDING_KEY) or {}
        if (pending.get('number'), pending.get('id_code')) == (number, id_code):
            lookup = pending['lookup']
        elif _lookup_allowed():
            lookup = Partner._cr_hacienda_lookup(number)
        else:
            raise UserError(_("Too many identification lookups. Try again in an hour."))
        if lookup and lookup['id_code'] and lookup['id_code'] != id_code:
            raise UserError(_("Hacienda registers this number with another identification type. Check the type."))
        name = (lookup or {}).get('name') or values['name']
        if not name:
            raise UserError(_("Hacienda did not give the name for this number. Write it."))
        codes = [code for code, __ in (lookup or {}).get('choices', [])]
        if len(codes) > 1 and activity_code not in codes:
            request.session[PENDING_KEY] = {'number': number, 'id_code': id_code, 'lookup': lookup}
            return None, lookup
        if user_partner:
            partner = user_partner._cr_third_party_receptor(
                id_code, number, values['email'], lookup=lookup, activity_code=activity_code,
                lang=request.lang.code)
        else:
            partner = Partner.create({
                'name': name, 'email': values['email'], 'is_company': id_code == LEGAL_ID_CODE,
                'country_id': request.env.ref('base.cr').id, 'lang': request.lang.code,
            })
            partner._cr_set_einvoice_data(id_code, number, lookup=lookup, activity_code=activity_code)
        # a receptor just made without Hacienda's name has its number for name; a stored one keeps its own
        if not (lookup or {}).get('name') and partner.name == number:
            partner.name = name
        return partner, lookup
