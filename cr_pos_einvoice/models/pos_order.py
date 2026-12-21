from datetime import timedelta

import pytz

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class PosOrder(models.Model):
    _inherit = 'pos.order'

    # marked to invoice by the module, not by the cashier
    cr_auto_ticket = fields.Boolean(readonly=True, copy=False)
    cr_ticket_error = fields.Text("Missing electronic document", readonly=True, copy=False)
    cr_offline_sale = fields.Boolean(
        "Sold without internet", readonly=True, copy=False,
        help="The sale was charged without signal: its document takes the date and time of the sale and the "
             "situation \"without internet\".")

    @api.model
    def sync_from_ui(self, orders):
        return super(PosOrder, self.with_context(cr_from_till=True)).sync_from_ui(orders)

    @api.model
    def _cr_offline_age(self, order, existing_order):
        """How long ago the till charged a sale that found no signal, or None for any other. The till names those sales
        and gives its own clock: a sale that is just late is not one of them, and a phone set to another time counts
        the same."""
        phone_now = self.env.context.get('cr_phone_now')
        if (order.get('uuid') not in (self.env.context.get('cr_no_signal') or ()) or not phone_now
                or not order.get('date_order') or order.get('state') == 'draft'
                or (existing_order and existing_order.state != 'draft')
                or not self.env['pos.session'].browse(order.get('session_id')).company_id
                    ._cr_pos_issues_electronic_documents()):
            return None
        age = fields.Datetime.to_datetime(phone_now) - fields.Datetime.to_datetime(order['date_order'])
        return max(age, timedelta(0))

    @api.model
    def _process_order(self, order, existing_order):
        order.pop('cr_offline_sale', None)  # only the server says it
        age = self._cr_offline_age(order, existing_order)
        if age is not None:
            order['date_order'] = fields.Datetime.to_string(fields.Datetime.now() - age)
            order['cr_offline_sale'] = True
            # the point of sale stamps the server's time on the order on screen: this one was charged before
            self = self.with_context(current_order_uuid=False)
        return super()._process_order(order, existing_order)

    def _cr_needs_ticket(self):
        """Every sale of a company that issues electronic documents has one, also when the cashier asked for no
        invoice. Returning a sale that never had a document gives no credit note."""
        self.ensure_one()
        if (self.to_invoice or self.account_move or self.state == 'cancel' or not self.config_id.invoice_journal_id
                or not self.company_id._cr_pos_issues_electronic_documents()):
            return False
        sign = self.currency_id.compare_amounts(self.amount_total, 0)
        return sign > 0 or (sign < 0 and bool(self.refunded_order_id.account_move))

    def _cr_ticket_blocker(self):
        """Why no document can be made of this sale, if it cannot."""
        quantities = self.lines.mapped('qty')
        if any(quantity > 0 for quantity in quantities) and any(quantity < 0 for quantity in quantities):
            return self.env._("A return and a new sale in the same order cannot be documented: the return needs its own "
                     "credit note.")
        return False

    def _cr_set_ticket_error(self, error):
        self.cr_ticket_error = error
        self.message_post(body=self.env._("This sale has no electronic document: %s", error))

    def _process_saved_order(self, draft):
        # here and not in the till: a sale made without signal gets its ticket when it is synchronized
        if draft or not self.company_id._cr_pos_issues_electronic_documents():
            return super()._process_saved_order(draft)
        # the sale is paid: whatever document it needs, the one the cashier asked for too, must not undo it
        self = self.with_context(cr_pos_sync=True)
        if not self._cr_needs_ticket():
            return super()._process_saved_order(draft)
        blocker = self._cr_ticket_blocker()
        if blocker:
            order_id = super()._process_saved_order(draft)
            self._cr_set_ticket_error(blocker)
            return order_id
        vals = {'to_invoice': True, 'cr_auto_ticket': True}
        if not self.partner_id:
            vals['partner_id'] = self.env.ref('cr_pos_einvoice.partner_final_consumer').id
        self.write(vals)
        order_id = super(PosOrder, self.with_context(cr_pos_ticket=True))._process_saved_order(draft)
        # the till downloads the PDF of the orders marked to invoice: the cashier did not ask for one
        self.to_invoice = False
        return order_id

    def _force_create_picking_real_time(self):
        # the ticket is an invoice: its stock leaves with it, and not again when the session closes
        return super()._force_create_picking_real_time() or (
            self.cr_auto_ticket and self.company_id.anglo_saxon_accounting)

    def _get_invoice_post_context(self):
        return {**super()._get_invoice_post_context(), 'cr_pos_einvoice': True}

    def _cr_hacienda_payment_method(self):
        """The payment method of the invoice, which the document reports unless it can list several with their
        amounts: the method that received the largest amount, once the change is taken out of the cash it came from. What stays on the customer's account has not been paid: a sale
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
            # an invoice address has no identification of its own: the document goes to the company it belongs to
            partner = self.env['res.partner'].browse(vals.get('partner_id'))
            if not partner.identification_id and partner.commercial_partner_id.identification_id:
                vals['partner_id'] = partner.commercial_partner_id.id
            # a credit note mirrors the document it reverses, so it gives back the same VAT whatever the refund's
            # means of payment
            original = self.refunded_order_id.account_move
            if vals['move_type'] == 'out_refund' and original.number_electronic and original.payment_methods_id:
                vals['payment_methods_id'] = original.payment_methods_id.id
        if vals['move_type'] == 'out_invoice' and self._cr_is_sale_on_account():
            # the sale conditions are readable by accounting only, and a cashier sells without it
            term = self.env['account.payment.term'].browse(vals.get('invoice_payment_term_id')).sudo()
            # without a term, or with a cash one, the document would say the sale was paid on the spot. A term
            # that does give time is the customer's: without a sale condition it is left to be completed
            immediate = all(line.delay_type == 'days_after' and not line.nb_days for line in term.line_ids)
            if term.sale_conditions_id.code == '01' or (not term.sale_conditions_id and immediate):
                vals['invoice_payment_term_id'] = self.env.ref('cr_pos_einvoice.payment_term_on_account').id
        if self.cr_offline_sale and self.company_id._cr_pos_issues_electronic_documents():
            sale_time = pytz.utc.localize(self.date_order).astimezone(pytz.timezone('America/Costa_Rica'))
            vals.update(invoice_date=sale_time.date(), cr_offline_sale_datetime=self.date_order)
        # a customer chosen without asking for an invoice gets a ticket too; a return stays a credit note
        if self.env.context.get('cr_pos_ticket') and vals['move_type'] == 'out_invoice':
            vals['tipo_documento'] = 'TE'
        return vals

    def _cr_is_sale_on_account(self):
        """Whether part of the sale stays on the customer's account."""
        if not self.payment_ids or not self.company_id._cr_pos_issues_electronic_documents():
            return False
        on_account = self.payment_ids.filtered(lambda p: p.payment_method_id.type == 'pay_later')
        return self.currency_id.compare_amounts(sum(on_account.mapped('amount')), 0) > 0

    def _generate_pos_order_invoice(self):
        # the customer gets the email when Hacienda accepts the document, with its XML: not the bare PDF now
        order = self
        if self.company_id._cr_pos_issues_electronic_documents():
            order = self.with_context(generate_pdf=False)
        if not self.env.context.get('cr_pos_sync'):
            move = super(PosOrder, order)._generate_pos_order_invoice()
        else:
            # the sale is paid and the customer has left: a document that cannot be made does not hold it in the
            # till. It is kept with the reason, and Invoice makes the document once the data is corrected
            try:
                with self.env.cr.savepoint():
                    move = super(PosOrder, order)._generate_pos_order_invoice()
            except (UserError, ValidationError) as error:
                self._cr_set_ticket_error(str(error))
                return self.env['account.move']
        self.filtered('cr_ticket_error').cr_ticket_error = False
        return move
