import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Hacienda's code of the annulled document in a credit note's reference: invoice, ticket, export invoice.
TIPO_DOCUMENTO = {'FE': '01', 'TE': '04', 'FEE': '19'}


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    cr_einvoice_requested = fields.Boolean(
        string="Electronic Invoice", compute='_compute_cr_einvoice_requested', store=True, readonly=False,
        copy=False, tracking=True,
        help="The customer asked for an electronic invoice (FE), in their name or a third party's. Otherwise the "
             "order is invoiced with an electronic ticket (TE).")
    cr_einvoice_partner_id = fields.Many2one(
        'res.partner', string="Invoice in the Name of", copy=False,
        help="A third party (another person or a company) the customer asked to invoice. Empty: the customer.")
    cr_einvoice_choice_made = fields.Boolean(
        copy=False, help="Technical: the customer chose explicitly, so a new billing address keeps their choice.")
    cr_einvoice_verified = fields.Boolean(
        string="Billing Data Checked", compute='_compute_cr_einvoice_verified', store=True, readonly=False,
        copy=False,
        help="The customer's identification was confirmed by Hacienda's registry, or is a company's data kept "
             "by the sales team. If not, check it before invoicing, then tick this box.")

    @api.depends('partner_invoice_id', 'company_id')
    def _compute_cr_einvoice_requested(self):
        # Taxpayers (registered with an economic activity) get the FE by default, unless the company turned
        # that off, until they choose otherwise for this order; anyone can ask for it.
        for order in self:
            if not order.cr_einvoice_choice_made:
                partner = order.partner_invoice_id
                company = order.company_id or self.env.company
                order.cr_einvoice_requested = company.cr_einvoice_default_taxpayers and bool(partner) \
                    and partner._cr_einvoice_ready() and bool(partner.commercial_partner_id.activity_id)
            else:
                order.cr_einvoice_requested = order.cr_einvoice_requested

    @api.depends('partner_invoice_id.commercial_partner_id.cr_einvoice_checked',
                 'partner_invoice_id.commercial_partner_id.is_company', 'cr_einvoice_partner_id.cr_einvoice_checked')
    def _compute_cr_einvoice_verified(self):
        for order in self:
            if order.cr_einvoice_partner_id:
                order.cr_einvoice_verified = order.cr_einvoice_partner_id.cr_einvoice_checked
                continue
            commercial = order.partner_invoice_id.commercial_partner_id
            order.cr_einvoice_verified = commercial.is_company or commercial.cr_einvoice_checked

    def _prepare_invoice(self):
        """Website orders follow the customer's choice: FE in their name or a third party's, or TE. The FE
        is issued to a commercial partner, which holds the identification type, number and activities (a
        contact or an invoice address only shares the number). Orders entered in the backend keep
        cr_electronic_invoice's own choice, unless the company has them follow the order's too (never for
        export customers)."""
        invoice_vals = super()._prepare_invoice()
        ticket = self.env['account.move'].browse(self.env.context.get('cr_replaced_ticket'))
        if ticket:
            # the invoice that takes the place of a ticket refers to it (code 04)
            invoice_vals.update(ticket.sudo()._cr_reversal_reference_vals(
                self.env.ref('cr_electronic_invoice.ReferenceCode_4')))
        commercial = self.partner_invoice_id.commercial_partner_id
        if not self.website_id and (commercial.export or not self.company_id.cr_einvoice_backend_orders):
            return invoice_vals
        # The FE goes to the third party the customer named, or to the customer's commercial partner.
        receptor = self.cr_einvoice_partner_id or commercial
        if commercial.export:
            invoice_vals['tipo_documento'] = 'FEE'
        elif self.cr_einvoice_requested and receptor._cr_einvoice_ready():
            invoice_vals.update(tipo_documento='FE', partner_id=receptor.id)
        else:
            invoice_vals['tipo_documento'] = 'TE'
        return invoice_vals

    def _cr_live_invoices(self):
        """The order's customer invoices (or tickets) that are in force: not cancelled and not reversed by credit
        notes for the whole of them (a partial one leaves the invoice standing)."""
        def stands(invoice):
            notes = invoice.reversal_move_ids.filtered(lambda note: note.state == 'posted')
            return not notes or invoice.currency_id.compare_amounts(
                sum(notes.mapped('amount_total')), invoice.amount_total) < 0
        return self.sudo().invoice_ids.filtered(
            lambda inv: inv.move_type == 'out_invoice' and inv.state != 'cancel' and stands(inv))

    def _cr_invoice_and_send(self, strict=False):
        """Create and post the order's electronic invoice or ticket (once); `_cr_invoice_posted` lets other modules
        send it. The order is not blocked if that fails (Hacienda settings, customer data): the sales team is told in
        the chatter and the invoice is tried again later. `strict`: raise instead."""
        self.ensure_one()
        # sudo: salespeople and website customers have no accounting rights; the invoice is created and posted
        # by Odoo's own flow for the order they confirm or pay.
        order = self.sudo()
        if order._cr_live_invoices():
            return
        try:
            with self.env.cr.savepoint():
                invoice = order.with_context(raise_if_nothing_to_invoice=False)._create_invoices(final=True)
                if not invoice:
                    return
                invoice._portal_ensure_token()
                invoice.action_post()
                order._cr_invoice_posted(invoice)
        except Exception as error:
            if strict:
                raise
            _logger.exception("%s: the invoice could not be created", self.name)
            self.message_post(body=_("The invoice could not be created, it will be tried again later: %s",
                                     str(error)))

    def _cr_invoice_posted(self, invoice):
        """Hook: the invoice of the order was just posted (to e-mail it, for example)."""
        return invoice

    def _cr_replace_ticket_with_invoice(self):
        """The customer asked for an invoice after the ticket was issued (the choice is already on the order): the
        ticket is cancelled with a credit note, the invoice is issued and sent, and a payment already applied to the
        ticket settles the invoice instead."""
        self.ensure_one()
        order = self.sudo()
        tickets = order._cr_live_invoices().filtered(lambda inv: inv.state == 'posted' and inv.tipo_documento != 'FE')
        if not tickets or not order.cr_einvoice_requested:
            raise UserError(_("Order %s has no ticket to replace with an invoice.", order.name))
        others = tickets.invoice_line_ids.sale_line_ids.order_id - order
        if others or ('pos_order_ids' in tickets._fields and tickets.pos_order_ids):
            # the note would cancel the whole ticket and the invoice would bill this order alone
            raise UserError(_("The ticket of order %s also covers other sales: ask accounting to issue the invoice.",
                              order.name))
        if tickets.reversal_move_ids.filtered(lambda note: note.state != 'cancel'):
            # a second note for the whole ticket would credit more than was sold
            raise UserError(_("The ticket of order %s already has a credit note: ask accounting to issue the invoice.",
                              order.name))

        def receivable(lines):
            return lines.filtered(lambda line: line.account_id.account_type == 'asset_receivable')

        # The payments settling the ticket are unlinked from it, so that they can settle the invoice.
        payments = self.env['account.move.line']
        for ticket in tickets:
            lines = receivable(ticket.line_ids)
            payments |= lines.matched_credit_ids.credit_move_id
            lines.remove_move_reconcile()
        tickets.invalidate_recordset(['payment_state'])
        order._cr_credit_invoices(_("the customer asked for an invoice"), tickets)
        order.invalidate_recordset(['invoice_ids', 'invoice_status'])
        order.with_context(cr_replaced_ticket=tickets[:1].id)._cr_invoice_and_send(strict=True)
        invoice = order._cr_live_invoices()
        if payments and invoice:
            (receivable(invoice.line_ids) | payments).filtered(lambda line: not line.reconciled).reconcile()
        order.message_post(body=_("Ticket replaced by electronic invoice %s.", ', '.join(invoice.mapped('name'))))

    def _cr_credit_invoices(self, reason, invoices=None):
        """Cancelled order: its invoices in force (or the ones given) are cancelled with a credit note, as a posted
        electronic invoice can't be deleted. What was paid of them stays as the customer's credit until the refund is
        recorded."""
        self.ensure_one()
        # sudo: salespeople have no accounting rights.
        if invoices is None:
            invoices = self._cr_live_invoices().filtered(lambda inv: inv.state == 'posted')
        invoices = invoices.sudo()
        if not invoices:
            return
        today = fields.Date.context_today(self)
        credit_notes = invoices._reverse_moves([{
            'ref': _("Reversal of: %(move)s, %(reason)s", move=invoice.name, reason=reason),
            'date': today, 'invoice_date': today, 'invoice_date_due': today, 'journal_id': invoice.journal_id.id,
            'invoice_origin': invoice.invoice_origin, 'auto_post': 'no',
            **self._cr_credit_note_reference(invoice),
        } for invoice in invoices])
        # Posted through action_post, so that the credit note goes to Hacienda as the invoice did.
        credit_notes.action_post()
        for invoice, note in zip(invoices, credit_notes, strict=True):
            (invoice.line_ids | note.line_ids).filtered(
                lambda line: line.account_id.account_type == 'asset_receivable' and not line.reconciled).reconcile()
        notes = credit_notes
        self.message_post(body=_("Credit note issued: %s", ', '.join(notes.mapped('name'))))

    def _cr_credit_note_reference(self, invoice):
        """The reference Hacienda requires on a credit note (InformacionReferencia): code 01 "Anula documento de
        referencia" and the type of the annulled document (01 invoice, 04 ticket, 19 export invoice). These are the
        values the reversal wizard of cr_electronic_invoice sets; _reverse_moves alone leaves them empty."""
        document_code = TIPO_DOCUMENTO.get(invoice.tipo_documento, TIPO_DOCUMENTO['FE'])
        return {
            'invoice_id': invoice.id,
            'tipo_documento': 'NC',
            'reference_code_id': self.env.ref('cr_electronic_invoice.ReferenceCode_1').id,
            'reference_document_id': self.env['reference.document'].search([('code', '=', document_code)], limit=1).id,
            'economic_activity_id': invoice.economic_activity_id.id,
            'receiver_economic_activity_id': invoice.receiver_economic_activity_id.id,
            'payment_methods_id': invoice.payment_methods_id.id,
            'state_tributacion': False,
        }
