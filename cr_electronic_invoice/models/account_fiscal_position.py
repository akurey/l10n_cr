import logging

from odoo import Command, api, models

from .account_move import EXONERATION_FISCAL_POSITION

_logger = logging.getLogger(__name__)


class AccountFiscalPosition(models.Model):
    _inherit = 'account.fiscal.position'

    @api.model
    def _cr_ensure_positions(self, companies=None):
        """The fiscal positions of a sale that carries no VAT, for each Costa Rican company with a sales VAT: exempt,
        exported and exonerated. Chosen by hand on the order or invoice. A company that already has one of them (by
        what it maps to, or by its name, even archived) keeps it as it is. A tax tied to a position stops being offered
        anywhere else, so each position gets its own copy of the VAT it gives."""
        # sudo: installation of the module or of the chart, not a user action
        env = self.sudo().with_context(lang='en_US', active_test=False).env
        companies = (companies or env['res.company'].search([])).with_env(env)
        companies = companies.filtered(lambda c: c.account_fiscal_country_id.code == 'CR')
        env['account.fiscal.position']._cr_name_in_spanish(companies)
        for company in companies:
            # a chart loaded after the module left its VAT without the codes of the rate
            env['account.tax'].search([('company_id', '=', company.id)])._cr_fill_iva_codes()
            # the VAT of the sales: not one that already replaces another (the destination of a position)
            ivas = env['account.tax'].search([
                ('company_id', '=', company.id), ('type_tax_use', '=', 'sale'), ('amount_type', '=', 'percent'),
                ('amount', '>', 0), ('tax_code', '=', '01'), ('has_exoneration', '=', False), ('active', '=', True),
            ]).filtered(lambda tax: not tax.original_tax_ids).sorted(lambda tax: (-tax.amount, tax.sequence, tax.id))
            if not ivas:
                continue
            env['account.fiscal.position']._cr_ensure_zero_position(
                company, ivas, ('Exempt', 'Exento'), ('IVA exempt', 'IVA Exento'),
                {'tax_code': '00', 'iva_tax_code': 'N/A'}, ('cr_electronic_invoice.tax_group_Exento', 'Exento'),
                other_names=('Exenta',), maps=lambda tax: tax.tax_code == '00')
            env['account.fiscal.position']._cr_ensure_zero_position(
                company, ivas, ('Export', 'Exportación'), ('IVA 0% (export)', 'IVA 0% (exportación)'),
                {'tax_code': '01', 'iva_tax_code': '01'}, ('cr_electronic_invoice.tax_group_IVA0', 'IVA 0%'),
                other_names=('Exportaciones',),
                maps=lambda tax: not tax.amount and tax.iva_tax_code == '01' and not tax.has_exoneration)
            env['account.fiscal.position']._cr_ensure_exoneration_position(
                company, ivas.filtered(lambda tax: tax.amount == 13))

    @api.model
    def _cr_name_in_spanish(self, companies):
        """Positions a database already has under an English name of the module get the Spanish one. A name someone
        changed, in either language, stays as it is."""
        spanish = {'Exempt': 'Exento', 'Export': 'Exportación'}
        installed = [code for code, _name in self.env['res.lang'].get_installed() if code.startswith('es')]
        for position in self.with_context(active_test=False).search([('company_id', 'in', companies.ids)]):
            english = position.with_context(lang='en_US').name
            langs = [lang for lang in installed if position.with_context(lang=lang).name == english]
            if english in spanish and langs:
                position.update_field_translations('name', {lang: spanish[english] for lang in langs})

    def _cr_positions_of(self, company, names):
        """The company's positions (archived too) with one of these names, in any language."""
        langs = ['en_US'] + [code for code, _name in self.env['res.lang'].get_installed()]
        wanted = {name.casefold() for name in names}
        return self.search([('company_id', '=', company.id)]).filtered(
            lambda position: wanted & {(position.with_context(lang=lang).name or '').casefold() for lang in langs})

    def _cr_translate(self, records, field, spanish):
        langs = [code for code, _name in self.env['res.lang'].get_installed() if code.startswith('es')]
        if langs:
            records.update_field_translations(field, {lang: spanish for lang in langs})

    def _cr_tax_group_of(self, company, xmlid, name):
        """The module's tax group for this company, else one of its own with the same name: the groups of the
        module's data belong to one company only and loading a chart of accounts removes them. Without it the 0 %%
        tax would be totalled with the VAT it replaces."""
        group = self.env.ref(xmlid, raise_if_not_found=False)
        if group and group.company_id == company:
            return group
        groups = self.env['account.tax.group']
        return groups.search([('company_id', '=', company.id), ('name', '=', name)], limit=1) or groups.create({
            'name': name, 'sequence': 0, 'country_id': self.env.ref('base.cr').id, 'company_id': company.id})

    def _cr_ensure_zero_position(self, company, ivas, names, tax_names, codes, group_ref, other_names, maps):
        """The position that replaces every VAT of `ivas` by one tax at 0 % with the codes of its case."""
        existing = self.search([('company_id', '=', company.id)]).filtered(
            lambda position: any(tax.type_tax_use == 'sale' and maps(tax) for tax in position.tax_ids))
        if existing or self._cr_positions_of(company, names + other_names):
            return
        taxes = self.env['account.tax']
        tax = taxes.search([('company_id', '=', company.id), ('type_tax_use', '=', 'sale'),
                            ('name', '=', tax_names[0])], limit=1)
        # tied to the position it is no longer offered elsewhere: not one that products already carry
        if tax and (tax.amount or tax.tax_code != codes['tax_code']
                    or self.env['product.template'].search_count([('taxes_id', 'in', tax.ids)], limit=1)):
            _logger.warning("Position %s not created for %s: the tax %s (id %s) has its name and cannot be taken "
                            "for it (not at 0 %% with those codes, or used by products).",
                            names[0], company.display_name, tax.name, tax.id)
            return
        position = self.create({'name': names[0], 'company_id': company.id})
        self._cr_translate(position, 'name', names[1])
        links = {'fiscal_position_ids': [Command.link(position.id)],
                 'original_tax_ids': [Command.link(iva.id) for iva in ivas]}
        if tax:
            tax.write({'active': True, **links})
            return
        group = self._cr_tax_group_of(company, *group_ref)
        tax = ivas[0].copy({
            'name': tax_names[0], 'amount': 0.0, 'invoice_label': False, 'description': False,
            'iva_tax_desc': tax_names[1], 'has_exoneration': False, 'percentage_exoneration': 0.0, 'tax_root': False,
            **codes, 'tax_group_id': group.id,
            'fiscal_position_ids': [Command.set(position.ids)], 'original_tax_ids': [Command.set(ivas.ids)],
            # the copy must not inherit the replacements of the IVA it comes from
            'replacing_tax_ids': [Command.clear()],
        })
        self._cr_translate(tax, 'name', tax_names[1])

    def _cr_ensure_exoneration_position(self, company, ivas):
        """The position an exonerated customer's sale carries (its name is what asks for the authorization, so it is not
        translated), replacing the 13 % VAT by its exoneration in full. The invoice lowers it to what the customer's
        authorization covers."""
        position = self._cr_positions_of(company, (EXONERATION_FISCAL_POSITION,))[:1]
        if not ivas or any(tax.has_exoneration for tax in position.tax_ids):
            return
        position = position or self.create({'name': EXONERATION_FISCAL_POSITION, 'company_id': company.id})
        for iva in ivas:
            tax = iva._cr_exoneration_tax(100, position).sudo()
            tax.write({'fiscal_position_ids': [Command.link(position.id)], 'original_tax_ids': [Command.link(iva.id)]})
