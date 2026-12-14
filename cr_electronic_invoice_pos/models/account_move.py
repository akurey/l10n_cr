from odoo import models


class AccountMove(models.Model):
    _inherit = 'account.move'

    def get_invoice_sequence(self):
        """The electronic document of a sale of the point of sale is its order, and its invoice is posted without a
        key. Reset to draft and confirmed again, the invoice would take its own and Hacienda would get the sale twice."""
        orders = self.sudo().pos_order_ids.filtered(
            lambda o: o.number_electronic and o.state_tributacion not in ('rechazado', 'rejected', 'no_aplica'))
        if orders:
            self._message_log(body=self.env._(
                "The electronic document of this sale is the one of the point of sale order %(order)s: the invoice "
                "takes no key of its own.", order=', '.join(orders.mapped('name'))))
            return False, False
        return super().get_invoice_sequence()
