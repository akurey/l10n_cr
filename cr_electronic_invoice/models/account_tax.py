from odoo import models, fields, api, _
from odoo.tools import float_round
from odoo.exceptions import UserError


class IvaCodeType(models.Model):
    _inherit = "account.tax"

    tax_code = fields.Char(string="Tax Code")
    iva_tax_desc = fields.Char(string="VAT Tax Rate", default='N/A')
    iva_tax_code = fields.Char(string="VAT Rate Code", default='N/A')
    has_exoneration = fields.Boolean(string="Has Exoneration")
    # Points of the parent tax that are exonerated (13 = all of a 13 % IVA, 6.5 = half of it)
    percentage_exoneration = fields.Float(string="Percentage of VAT Exoneration", digits=(16, 2))
    tax_root = fields.Many2one("account.tax", string="Parent Tax")
    non_tax_deductible = fields.Boolean(string='Indicates if this tax is no deductible for Rent and VAT',)

    # Rate of the VAT -> code of the rate (CodigoTarifaIVA) of the Hacienda schema, the same ones of the taxes this
    # module ships; the IVA of the standard chart of accounts has none and the XML came out invalid without it
    IVA_RATE_CODES = {1.0: '02', 2.0: '03', 4.0: '04', 13.0: '08'}

    @api.model_create_multi
    def create(self, vals_list):
        return super().create(vals_list)._cr_fill_iva_codes()

    def _cr_fill_iva_codes(self):
        """Gives the codes of the rate to the Costa Rica sales VAT (percentage) that has none, as the taxes of the
        standard chart of accounts: they are left as they are when they already have one. Only sales: the XML of a
        sale needs the codes, and a purchase tax with them would be found by the import of a supplier's invoice
        (api_facturae looks the tax up by code) before the tax of this module."""
        for tax in self:
            if (tax.tax_code or tax.has_exoneration or tax.country_id.code != 'CR' or tax.amount_type != 'percent'
                    or tax.type_tax_use != 'sale'):
                continue
            code = self.IVA_RATE_CODES.get(float(tax.amount))
            if code:
                tax.write({'tax_code': '01', 'iva_tax_code': code,
                           'iva_tax_desc': tax.iva_tax_desc if tax.iva_tax_desc != 'N/A' else tax.name})
        return self

    @api.onchange('percentage_exoneration')
    def _onchange_percentage_exoneration(self):
        self.tax_compute_exoneration()

    @api.onchange('tax_root')
    def _onchange_tax_root(self):
        self.tax_compute_exoneration()

    def _cr_exoneration_tax(self, percentage, fiscal_position=False):
        """The exonerated version of this sale IVA for a customer whose authorization exonerates `percentage` % of it:
        found, or created once (tied to the fiscal position so that it is offered only there)."""
        self.ensure_one()
        points = float_round(self.amount * percentage / 100, 2)
        # sudo: a salesperson invoicing an exonerated customer may not manage taxes; only this IVA's copy is made
        taxes = self.env['account.tax'].sudo()
        # archived copies too: a second copy with the same name could never be unarchived
        tax = taxes.with_context(active_test=False).search(
            [('has_exoneration', '=', True), ('tax_root', '=', self.id), ('percentage_exoneration', '=', points),
             ('type_tax_use', '=', 'sale'), ('company_id', '=', self.company_id.id)], order='active desc', limit=1)
        if tax and not tax.active:
            tax.active = True
        if not tax:
            tax = self.sudo().copy({
                'name': _('%(tax)s (%(percentage)s%% exonerated)', tax=self.name, percentage=f'{percentage:g}'),
                'invoice_label': False,
                'description': False, 'amount': self.amount - points, 'has_exoneration': True,
                'tax_root': self.id, 'percentage_exoneration': points,
                'fiscal_position_ids': [fields.Command.set(fiscal_position.ids)] if fiscal_position else False,
                # the copy must not inherit the replacements of the IVA it comes from
                'replacing_tax_ids': [fields.Command.clear()],
            })
        elif fiscal_position and tax.fiscal_position_ids and fiscal_position not in tax.fiscal_position_ids:
            tax.fiscal_position_ids = [fields.Command.link(fiscal_position.id)]
        return tax.sudo(False)

    def _cr_exonerated_for(self, partner, cabys, fiscal_position=False):
        """These taxes of a sale line for an exonerated customer: the IVA becomes its exonerated version for the
        customer's percentage when the line's CABYS is in the customer's authorization, and stays the full IVA
        otherwise (also when the customer has no authorized CABYS yet). Other taxes are kept."""
        authorized = cabys and 0 < partner.percentage_exoneration <= 100 and cabys in partner._cr_exoneration_cabys()
        result = self.browse()
        for tax in self:
            iva = tax.tax_root if tax.has_exoneration else tax
            if iva.tax_code != '01' or iva.type_tax_use != 'sale' or not iva.amount:
                result |= tax
            elif authorized:
                result |= iva._cr_exoneration_tax(partner.percentage_exoneration, fiscal_position)
            else:
                result |= iva
        return result

    def _cr_price_from_included(self, amount, currency, product=None):
        """The price to store so that `amount` is what is charged with these taxes."""
        if not self or all(tax.price_include for tax in self):
            return amount
        return self.with_context(force_price_include=True).compute_all(
            amount, currency, 1.0, product=product)['total_excluded']

    def tax_compute_exoneration(self):
        if self.percentage_exoneration <= 13:
            if self.tax_root:
                self.amount = self.tax_root.amount - self.percentage_exoneration
        else:
            raise UserError(_('El porcentaje no puede ser mayor a 13'))
