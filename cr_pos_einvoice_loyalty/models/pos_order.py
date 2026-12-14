from odoo import api, models
from odoo.addons.cr_electronic_invoice.models.account_move import MAX_SHARED_DISCOUNTS


class PosOrder(models.Model):
    _inherit = 'pos.order'

    @api.model
    def _get_invoice_lines_values(self, line_values, pos_line, move_type):
        values = super()._get_invoice_lines_values(line_values, pos_line, move_type)
        code = self._cr_line_discount_code(pos_line)
        # Hacienda takes few codes on a line: past that, the sale goes out with them all as commercial rather than
        # without its document. One place is left for 07, a discount typed by the cashier
        if code and len(self._cr_order_discount_codes(pos_line.order_id)) < MAX_SHARED_DISCOUNTS:
            values['discount_code_id'] = code.id
        return values

    @api.model
    def _cr_order_discount_codes(self, order):
        codes = self.env['discount.code']
        for line in order.lines:
            codes |= self._cr_line_discount_code(line)
        return codes

    @api.model
    def _cr_line_discount_code(self, pos_line):
        """Discount code of the program whose reward made this line. A return and a sales order charged at the
        register carry no reward of their own: it is the one of the line they come from."""
        # sudo: the cashier has no access to the loyalty programs
        line = pos_line.sudo()
        sold = line.refunded_orderline_id
        for source in (line, sold):
            reward = source.reward_id
            # only with the sales apps of the point of sale installed
            if not reward and 'sale_order_line_id' in source._fields:
                sale_line = source.sale_order_line_id
                if 'reward_id' in sale_line._fields:
                    reward = sale_line.reward_id
            if reward:
                return reward.program_id.cr_discount_code_id
        return self.env['discount.code']
