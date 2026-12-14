from collections import defaultdict

from odoo import models

# the XML takes four means of payment at most
MAX_PAYMENT_METHODS = 4
OTHER_PAYMENT_CODE = '99'
CASH_PAYMENT_CODE = '01'
CARD_PAYMENT_CODE = '02'


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _post(self, soft=True):
        """The point of sale posts its invoice with _post, which skips the action_post of cr_electronic_invoice: it
        kept the journal's ordinary number, had no key and was never sent to Hacienda. Its posting goes through
        action_post instead (electronic sequence by document type, key and name), which ends in _post."""
        if not self.env.context.get('cr_pos_einvoice'):
            return super()._post(soft=soft)
        moves = self.with_context(cr_pos_einvoice=False)
        issuing = moves.filtered(lambda m: m.state == 'draft' and m.is_sale_document()
                                 and m.company_id._cr_pos_issues_electronic_documents())
        # a credit note has to refer to an electronic document: there is none for a sale that was not invoiced,
        # or that was made while electronic invoicing was disabled
        nothing_to_credit = issuing.filtered(
            lambda m: m.move_type == 'out_refund' and not m.reversed_entry_id.number_electronic)
        electronic = issuing - nothing_to_credit
        electronic.with_context(cr_pos_document=True).action_post()
        posted = super(AccountMove, moves - electronic)._post(soft=soft)
        for move in nothing_to_credit:
            if move.reversed_entry_id or move.sudo().pos_order_ids.refunded_order_id:
                reason = move.env._(
                    "The sale this note returns has no electronic document: the note is not sent to Hacienda.")
            else:
                reason = move.env._(
                    "This note is not linked to the sale it returns, so it is not sent to Hacienda: if that sale has "
                    "an electronic document, issue the credit note from its invoice.")
            move._cr_pos_leave_out_of_hacienda(reason)
        for move in electronic.filtered(lambda m: m.state == 'posted' and not m.number_electronic):
            move._cr_pos_leave_out_of_hacienda(move.env._(
                "The journal %(journal)s has no electronic sequence for this document: it is not sent to Hacienda.",
                journal=move.journal_id.display_name))
        return electronic | posted

    def _cr_pos_leave_out_of_hacienda(self, reason):
        self.ensure_one()
        self.tipo_documento = 'disabled'
        self._message_log(body=reason)

    def _cr_payment_method_totals(self, total, vat_given_back=0.0):
        """A sale of the point of sale paid with several means reports each one with what it covered of the
        document. A credit note, and a sale partly on the customer's account, report only the invoice's method."""
        single = super()._cr_payment_method_totals(total, vat_given_back)
        payments = self.sudo().pos_order_ids.payment_ids
        if self.move_type != 'out_invoice' or any(p.payment_method_id.type == 'pay_later' for p in payments):
            return single
        received = defaultdict(float)
        for payment in payments:
            # the change is a negative payment in cash: it comes out of the cash
            method = payment.payment_method_id._cr_hacienda_payment_method()
            received[str(method.sequence)] += payment.amount
        amounts = sorted(((code, round(amount, 5)) for code, amount in received.items()
                          if round(amount, 5) > 0), key=lambda item: item[1], reverse=True)
        if len(amounts) < 2:
            return single
        if len(amounts) > MAX_PAYMENT_METHODS:
            kept = dict(amounts[:MAX_PAYMENT_METHODS - 1])
            kept[OTHER_PAYMENT_CODE] = kept.get(OTHER_PAYMENT_CODE, 0) + sum(
                amount for code, amount in amounts[MAX_PAYMENT_METHODS - 1:])
            amounts = list(kept.items())
        # the amounts add up to the document: the VAT given back was charged to the card and is not part of it,
        # and whatever still differs is the till's rounding, which is made in cash
        amounts = dict(amounts)
        if vat_given_back and CARD_PAYMENT_CODE in amounts:
            amounts[CARD_PAYMENT_CODE] -= vat_given_back
        rounded = CASH_PAYMENT_CODE if CASH_PAYMENT_CODE in amounts else next(iter(amounts))
        amounts[rounded] += total - sum(amounts.values())
        amounts = {code: round(amount, 5) for code, amount in amounts.items()}
        if min(amounts.values()) <= 0:
            return single
        return list(amounts.items())

    def get_invoice_sequence(self):
        """A paid sale cannot be held by the customer's data, so the point of sale chooses the document it can
        issue: an export invoice for an export customer, a ticket for one whose tax ID has no type."""
        # also when a document Hacienda rejected is replaced, which asks for a new sequence outside the till
        of_the_till = self.env.context.get('cr_pos_document') or self.sudo().pos_order_ids
        # off next to a module that gives the key to the sale itself
        if not (of_the_till and self.is_sale_document() and self.company_id._cr_pos_issues_electronic_documents()):
            return super().get_invoice_sequence()
        kind = self._cr_pos_document_type()
        sequence = self.journal_id[f'{kind}_sequence_id']
        # next_by_id of no sequence is an SQL error
        return kind, sequence.next_by_id() if sequence else False

    def _cr_pos_document_type(self):
        self.ensure_one()
        if self.move_type == 'out_refund':
            return 'NC'
        partner = self.partner_id
        # left out of Hacienda by an earlier posting (no sequence then) and posted again
        if self.tipo_documento not in ('FE', 'TE', 'FEE'):
            self.tipo_documento = 'TE' if any(self.sudo().pos_order_ids.mapped('cr_auto_ticket')) else 'FE'
        if partner.commercial_partner_id.export:
            self.tipo_documento = 'FEE'
        elif partner.vat and not partner.identification_id:
            self.tipo_documento = 'TE'
            self._message_log(body=self.env._(
                "%(customer)s has a tax ID without identification type: an electronic ticket was issued instead of "
                "an invoice.", customer=partner.display_name))
        elif self.tipo_documento == 'FE' and (not partner.vat or partner.identification_id.code == '05'):
            self.tipo_documento = 'TE'
        return self.tipo_documento

    def _cr_refer_to_reversed_entry(self):
        # the reference code compares the totals: the VAT given back has to be in the note's by then
        if self.env.context.get('cr_pos_document'):
            for move in self.filtered(lambda m: m.move_type == 'out_refund'):
                move._update_iva_devuelto_line()
        return super()._cr_refer_to_reversed_entry()

    def _update_iva_devuelto_line(self):
        moves = self
        if self.env.context.get('cr_pos_document'):
            # the point of sale posts with skip_invoice_sync: the new line would not reach the totals
            moves = self.with_context(skip_invoice_sync=False)
        return super(AccountMove, moves)._update_iva_devuelto_line()
