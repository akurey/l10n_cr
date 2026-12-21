from odoo import models, fields, api


class ProductElectronic(models.Model):
    _inherit = "product.template"

    @api.model
    def _default_code_type_id(self):
        # sudo: the default applies to whoever creates the product, also users
        # who can't read code types (the field is hidden from them).
        code_type_id = self.env['code.type.product'].sudo().search(
            [('code', '=', '04')], limit=1)
        return code_type_id or False

    commercial_measurement = fields.Char(string="Commercial Unit")
    code_type_id = fields.Many2one("code.type.product",
                                   string="Code Type",
                                   default=_default_code_type_id)

    tariff_head = fields.Char(string="Export Tax rate",
                              help='Tax rate to apply for exporting invoices')

    cabys_code = fields.Char(string="CAByS Code",
                             help='CAByS code from Ministerio de Hacienda')

    economic_activity_id = fields.Many2one("economic.activity",
                                           string="Economic Activity",
                                           help='Economic activity code from Ministerio de Hacienda')

    non_tax_deductible = fields.Boolean(string='Is Non Tax Deductible',
                                        help='Indicates if this product is non-tax deductible')

    iva_devuelto_tarjeta = fields.Boolean(
        string='IVA Devuelto con Tarjeta',
        help='Si está activo, el IVA de este producto/servicio se devuelve automáticamente cuando el pago es con tarjeta.'
    )

    frm_ws_ambiente = fields.Selection(
        selection=[('disabled', 'Deshabilitado'),
                  ('api-stag', 'Pruebas'),
                  ('api-prod', 'Producción')],
        string="Environment",
        compute="_compute_frm_ws_ambiente",
    )

    cr_price_with_tax = fields.Monetary(
        string="Price with VAT", currency_field='currency_id',
        compute='_compute_cr_price_with_tax', inverse='_inverse_cr_price_with_tax',
        help="Sale price as the customer pays it, with VAT. Write it here and the price without VAT is calculated.")
    cr_show_price_with_tax = fields.Boolean(
        string="Show Price with VAT", compute='_compute_cr_show_price_with_tax')

    def _cr_price_taxes(self):
        """The taxes the price of the product is charged with. A combo is sold line by line with the taxes of what it is
        made of (its own are not used and the form hides them): those, when every option has the same ones."""
        self.ensure_one()
        taxes = self.taxes_id
        of_options = self._cr_option_taxes()
        if of_options and all(other == of_options[0] for other in of_options):
            return of_options[0]
        return taxes._filter_taxes_by_company(self.env.company)

    def _cr_option_taxes(self):
        """The taxes, in the current company, of each option of a combo."""
        self.ensure_one()
        if self.type != 'combo':
            return []
        return [item.product_id.taxes_id._filter_taxes_by_company(self.env.company)
                for item in self.combo_ids.combo_item_ids]

    def _cr_current_price_with_tax(self):
        self.ensure_one()
        taxes = self._cr_price_taxes()
        if not taxes:
            return self.list_price
        return taxes.compute_all(
            self.list_price, self.currency_id, 1.0, product=self.product_variant_id)['total_included']

    @api.depends('list_price', 'taxes_id', 'currency_id', 'type', 'combo_ids')
    @api.depends_context('company')
    def _compute_cr_price_with_tax(self):
        for product in self:
            product.cr_price_with_tax = product._cr_current_price_with_tax()

    def _inverse_cr_price_with_tax(self):
        for product in self:
            # saved again as it was shown: the price without VAT keeps all its decimals
            if product.currency_id.compare_amounts(product.cr_price_with_tax, product._cr_current_price_with_tax()):
                product.list_price = product._cr_price_taxes()._cr_price_from_included(
                    product.cr_price_with_tax, product.currency_id, product.product_variant_id)

    @api.onchange('cr_price_with_tax')
    def _onchange_cr_price_with_tax(self):
        # the form shows the price without VAT as soon as the other is written
        self._inverse_cr_price_with_tax()

    @api.depends('type', 'combo_ids')
    @api.depends_context('company')
    def _compute_cr_show_price_with_tax(self):
        costa_rica = self.env.company.account_fiscal_country_id.code == 'CR'
        for product in self:
            # a combo whose options carry different taxes has no single price with VAT
            of_options = product._cr_option_taxes()
            product.cr_show_price_with_tax = costa_rica and all(other == of_options[0] for other in of_options)

    def _compute_frm_ws_ambiente(self):
        ambiente = self.env.company.frm_ws_ambiente
        for product in self:
            product.frm_ws_ambiente = ambiente


class ProductCategory(models.Model):
    _inherit = "product.category"

    economic_activity_id = fields.Many2one("economic.activity",
                                           string="Economic Activity",
                                           help='Economic activity code from Ministerio de Hacienda')

    cabys_code = fields.Char(string="CAByS Code",
                             help='CAByS code from Ministerio de Hacienda')
