from odoo import api, fields, models


class ProductCombo(models.Model):
    _inherit = 'product.combo'

    cr_show_price_with_tax = fields.Boolean(
        string="Show Price with VAT", compute='_compute_cr_show_price_with_tax')

    @api.depends_context('company')
    def _compute_cr_show_price_with_tax(self):
        self.cr_show_price_with_tax = self.env.company.account_fiscal_country_id.code == 'CR'


class ProductComboItem(models.Model):
    _inherit = 'product.combo.item'

    cr_extra_price_incl_tax = fields.Monetary(
        string="Extra Price (VAT included)", currency_field='currency_id',
        compute='_compute_cr_extra_price_incl_tax', inverse='_inverse_cr_extra_price_incl_tax',
        help="What choosing this option adds for the customer, with VAT.")

    def _cr_extra_taxes(self):
        self.ensure_one()
        return self.product_id.taxes_id._filter_taxes_by_company(self.env.company)

    def _cr_current_extra_price_incl_tax(self):
        self.ensure_one()
        taxes = self._cr_extra_taxes()
        if not taxes or not self.extra_price:
            return self.extra_price
        return taxes.compute_all(self.extra_price, self.currency_id)['total_included']

    @api.depends('extra_price', 'product_id')
    @api.depends_context('company')
    def _compute_cr_extra_price_incl_tax(self):
        for item in self:
            item.cr_extra_price_incl_tax = item._cr_current_extra_price_incl_tax()

    @api.onchange('cr_extra_price_incl_tax')
    def _onchange_cr_extra_price_incl_tax(self):
        # a new option keeps what was written, and the form shows its price without VAT at once
        self._inverse_cr_extra_price_incl_tax()

    def _inverse_cr_extra_price_incl_tax(self):
        for item in self:
            # saved again as it was shown: the price without VAT keeps all its decimals
            if item.currency_id.compare_amounts(item.cr_extra_price_incl_tax, item._cr_current_extra_price_incl_tax()):
                item.extra_price = item._cr_extra_taxes()._cr_price_from_included(
                    item.cr_extra_price_incl_tax, item.currency_id)
