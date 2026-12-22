import logging

from odoo import fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)
# the dates of an electronic document are the ones of Costa Rica, whoever asks for it
CR_TZ = 'America/Costa_Rica'


class PosOrder(models.Model):
    _inherit = 'pos.order'

    def _cr_has_electronic_ticket(self):
        """Whether the document of this sale is an electronic ticket Hacienda was given."""
        self.ensure_one()
        move = self.account_move
        return bool(move.move_type == 'out_invoice' and move.tipo_documento == 'TE' and move.number_electronic)

    def _cr_ticket_invoice_blocker(self):
        """Why the customer cannot get an invoice for this ticket from the link, if they cannot."""
        self.ensure_one()
        ticket = self.account_move
        contact_us = self.env._("This sale cannot be changed to an invoice here. Contact us to get it.")
        if not self.company_id._cr_pos_issues_electronic_documents() or ticket.state != 'posted':
            return contact_us
        # a return or a credit note: the sale is no longer the one on the ticket
        returns = self.lines.refund_orderline_ids.order_id.filtered(lambda order: order.state != 'cancel')
        notes = ticket.reversal_move_ids.filtered(lambda move: move.state != 'cancel')
        if returns or notes or len(ticket.pos_order_ids) > 1 or self.currency_id.compare_amounts(
                self.amount_total, 0) <= 0:
            return contact_us
        # what is on the customer's account is still owed by whoever the ticket names
        if any(payment.payment_method_id.type == 'pay_later' for payment in self.payment_ids):
            return contact_us
        # without an answer yet; any other state does not change by waiting
        if ticket.state_tributacion in (False, 'recibido', 'procesando', 'ne'):
            return self.env._("Hacienda has not accepted your ticket yet. Try again in a few minutes.")
        if ticket.state_tributacion != 'aceptado':
            return contact_us
        return False

    def _cr_invoice_ticket(self, partner):
        """Replace the electronic ticket of this sale with an electronic invoice to `partner`: a credit note
        cancels the ticket and the invoice declares the sale again. The payments are not touched.

        Raises UserError, leaving everything as it was, when either document cannot be made."""
        self.ensure_one()
        # the public visitor of the link has no time zone, and UTC is already tomorrow in the evening
        order = self.sudo().with_company(self.company_id).with_context(
            allowed_company_ids=self.company_id.ids, generate_pdf=False, tz=CR_TZ)
        if not self.env['res.company']._with_locked_records(order, allow_raising=False):
            raise UserError(self.env._("This sale is being processed. Try again in a few minutes."))
        if not order._cr_has_electronic_ticket():
            raise UserError(self.env._("This sale no longer has a ticket to replace."))
        blocker = order._cr_ticket_invoice_blocker()
        if blocker:
            raise UserError(blocker)
        # the savepoint undoes the records, not the consecutives: a failure after the credit note or the invoice took
        # its number leaves that number unused (a gap in the sequence), never repeated
        with self.env.cr.savepoint():
            ticket = order.account_move
            note = order._cr_cancel_ticket(ticket)
            # to_invoice keeps telling the closing of the session that the stock of this sale already left
            order.write({'partner_id': partner.id, 'cr_auto_ticket': False, 'to_invoice': True})
            invoice = order._create_invoice({
                **order._prepare_invoice_vals(),
                'tipo_documento': 'FE',
                'invoice_date': fields.Date.context_today(order),
                # issued now, with internet, also for a sale charged without signal
                'cr_offline_sale_datetime': False,
                # the rate of the ticket, so both documents declare the same amount in local currency
                'invoice_currency_rate': ticket.invoice_currency_rate,
            })
            invoice.with_context(**order._get_invoice_post_context())._post()
            if invoice.tipo_documento not in ('FE', 'FEE') or not invoice.number_electronic:
                raise UserError(self.env._("The electronic invoice cannot be issued. Contact us to get it."))
            # the invoice declares the same sale: a different total would leave money owed by one of the two
            if invoice.currency_id.compare_amounts(invoice.amount_total, ticket.amount_total):
                _logger.warning("POS order %s: the invoice totals %s and its ticket %s",
                                order.id, invoice.amount_total, ticket.amount_total)
                raise UserError(self.env._("The electronic invoice cannot be issued. Contact us to get it."))
            order._cr_move_payment_to_invoice(note, invoice)
            order.account_move = invoice
        ticket._message_log(body=self.env._(
            "Replaced by %(invoice)s at the customer's request; %(note)s cancels this ticket.",
            invoice=invoice._get_html_link(), note=note._get_html_link()))
        invoice._message_log(body=self.env._("Replaces the ticket %s.", ticket._get_html_link()))
        return invoice

    def _cr_cancel_ticket(self, ticket):
        """The posted credit note that cancels `ticket` in full."""
        self.ensure_one()
        note = ticket._reverse_moves([{
            **ticket._cr_reversal_reference_vals(self.env.ref('cr_electronic_invoice.ReferenceCode_1')),
            'tipo_documento': 'NC',
            'invoice_date': fields.Date.context_today(self),
            'date': fields.Date.context_today(self),
            'payment_methods_id': ticket.payment_methods_id.id,
            'economic_activity_id': ticket.economic_activity_id.id,
            'invoice_currency_rate': ticket.invoice_currency_rate,
        }])
        note.with_context(**self._get_invoice_post_context())._post()
        if note.state != 'posted' or not note.number_electronic:
            raise UserError(self.env._("The electronic invoice cannot be issued. Contact us to get it."))
        return note

    def _cr_move_payment_to_invoice(self, note, invoice):
        """What the customer paid settled the ticket: the credit note leaves that amount open in favour of the
        ticket's partner and the invoice leaves it open against its own. Settle one with the other."""
        self.ensure_one()
        credit = note.line_ids.filtered(lambda line: line.account_type == 'asset_receivable')
        debit = invoice.line_ids.filtered(lambda line: line.account_type == 'asset_receivable')
        if not (credit.account_id.reconcile and debit.account_id.reconcile):
            return
        # through an entry of the till even when the partner is the same: settled straight against the credit note,
        # the invoice would read as reversed
        label = self.env._("Ticket replaced by invoice %s", invoice.name)
        transfer = self.env['account.move'].sudo().create({
            'journal_id': self.config_id.journal_id.id,
            'date': fields.Date.context_today(self),
            'ref': label,
            'line_ids': [(0, 0, {
                'name': label,
                'account_id': line.account_id.id,
                'partner_id': line.partner_id.id,
                'currency_id': line.currency_id.id,
                'amount_currency': -sign * sum(credit.mapped('amount_currency')),
                'balance': -sign * sum(credit.mapped('balance')),
            }) for sign, line in ((1, credit[:1]), (-1, debit[:1]))],
        })
        transfer._post()
        to_ticket, to_invoice = transfer.line_ids
        (credit | to_ticket).reconcile()
        (to_invoice | debit).reconcile()
