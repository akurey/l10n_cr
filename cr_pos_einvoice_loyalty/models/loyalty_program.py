from odoo import api, fields, models
from odoo.exceptions import ValidationError

# 01 to 03 are gifts and bonuses (another treatment of the VAT) and 99 needs a description written per line
NOT_FOR_A_PROGRAM = ('01', '02', '03', '99')


class LoyaltyProgram(models.Model):
    _inherit = 'loyalty.program'

    cr_discount_code_id = fields.Many2one(
        'discount.code', string="Discount Code on the Invoice", domain=[('code', 'not in', NOT_FOR_A_PROGRAM)],
        help="How Hacienda reads the discount of this program on the electronic document: for example 04 for a "
             "discount by volume or 06 for a promotion. Left empty, 07 (commercial).")

    @api.constrains('cr_discount_code_id')
    def _check_cr_discount_code_id(self):
        # the domain of the field does not hold an import or an API call
        for program in self:
            if program.cr_discount_code_id.code in NOT_FOR_A_PROGRAM:
                raise ValidationError(program.env._(
                    'The program "%s" cannot use the discount code %s: gifts, bonuses and "other" discounts are '
                    'written on the document by hand.', program.name, program.cr_discount_code_id.code))
