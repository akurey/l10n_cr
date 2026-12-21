from odoo import models
from odoo.exceptions import UserError

from .electronic_invoice import NOT_DECLARED_STATES


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _cr_till_documents(self):
        """The point of sale orders whose electronic document is the one of these invoices' sale."""
        return self.sudo().pos_order_ids.filtered(
            lambda o: o.number_electronic and o.state_tributacion not in NOT_DECLARED_STATES)

    def _cr_check_credit_note_of_till_sale(self):
        """The invoice of an order with a key has none, so a credit note made from it would have nothing to
        refer to. The point of sale declares the return, as the credit note of the order."""
        for note in self.filtered(lambda m: m.move_type == 'out_refund' and not m.sudo().pos_order_ids):
            orders = (note.reversed_entry_id | note.invoice_id)._cr_till_documents()
            if orders:
                raise UserError(self.env._(
                    "The electronic document of this sale is the one of the point of sale order %(order)s: "
                    "make the return in the point of sale, which declares its credit note.",
                    order=', '.join(orders.mapped('name'))))

    def _post(self, soft=True):
        self._cr_check_credit_note_of_till_sale()
        return super()._post(soft)

    def get_invoice_sequence(self):
        """The electronic document of a sale of the point of sale is its order, and its invoice is posted without a
        key. Reset to draft and confirmed again, the invoice would take its own and Hacienda would get the sale
        twice."""
        self._cr_check_credit_note_of_till_sale()  # before a consecutive is taken
        orders = self._cr_till_documents()
        if orders:
            self._message_log(body=self.env._(
                "The electronic document of this sale is the one of the point of sale order %(order)s: the invoice "
                "takes no key of its own.", order=', '.join(orders.mapped('name'))))
            return False, False
        return super().get_invoice_sequence()
