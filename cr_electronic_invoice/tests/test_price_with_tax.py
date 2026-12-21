from odoo import Command
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestPriceWithTax(TransactionCase):
    """A price is written as the customer pays it, with VAT; the price without VAT is calculated."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        cr = cls.env.ref('base.cr')
        company.write({'account_fiscal_country_id': cr.id, 'currency_id': cls.env.ref('base.CRC').id})
        group = cls.env['account.tax.group'].create(
            {'name': "IVA de precios", 'company_id': company.id, 'country_id': cr.id})
        cls.iva = cls.env['account.tax'].create({
            'name': "IVA de precios", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01', 'iva_tax_code': '08',
            'price_include_override': 'tax_excluded', 'tax_group_id': group.id, 'company_id': company.id,
            'country_id': cr.id,
        })

    def _product(self, price, taxes=None):
        return self.env['product.template'].create({
            'name': "Producto de prueba", 'list_price': price,
            'taxes_id': [Command.set(self.iva.ids if taxes is None else taxes.ids)]})

    def test_the_price_with_vat_of_a_product(self):
        self.assertEqual(self._product(8400).cr_price_with_tax, 9492)
        self.assertEqual(self._product(8400, self.env['account.tax']).cr_price_with_tax, 8400)

    def test_writing_the_price_with_vat_sets_the_price_without_it(self):
        product = self._product(100)
        product.cr_price_with_tax = 9500
        self.assertAlmostEqual(product.list_price, 8407.07965, 4)
        self.assertEqual(product.cr_price_with_tax, 9500)
        with Form(product) as form:
            form.cr_price_with_tax = 7500
        self.assertAlmostEqual(product.list_price, 6637.16814, 4)
        self.assertEqual(product.cr_price_with_tax, 7500)

    def test_saving_the_price_as_shown_keeps_the_decimals(self):
        product = self._product(8407.07965)
        product.cr_price_with_tax = product.cr_price_with_tax
        self.assertEqual(product.list_price, 8407.07965)

    def test_a_combo_promotion_charges_the_price_written(self):
        head = self._product(100)
        options = self._product(5000).product_variant_id
        combo = self.env['product.combo'].create(
            {'name': "Opciones de prueba", 'combo_item_ids': [Command.create({'product_id': options.id})]})
        head.write({'type': 'combo', 'combo_ids': [Command.set(combo.ids)]})
        head.cr_price_with_tax = 25000
        self.assertAlmostEqual(head.list_price, 22123.89381, 4)
        order = self.env['sale.order'].create({
            'partner_id': self.env['res.partner'].create({'name': "Cliente de precios"}).id,
            'order_line': [Command.create({'product_id': head.product_variant_id.id})]})
        head_line = order.order_line
        self.env['sale.order.line'].create({
            'order_id': order.id, 'product_id': options.id, 'combo_item_id': combo.combo_item_ids.id,
            'linked_line_id': head_line.id})
        self.assertAlmostEqual(order.amount_total, 25000, 2)

    def test_the_extra_price_of_an_option_with_vat(self):
        options = self._product(5000).product_variant_id
        combo = self.env['product.combo'].create(
            {'name': "Opciones con recargo", 'combo_item_ids': [Command.create({'product_id': options.id})]})
        item = combo.combo_item_ids
        item.cr_extra_price_incl_tax = 1000
        self.assertAlmostEqual(item.extra_price, 884.95575, 4)
        self.assertEqual(item.cr_extra_price_incl_tax, 1000)

    def test_a_combo_of_different_taxes_has_no_price_with_vat(self):
        head = self._product(100)
        options = (self._product(5000) | self._product(5000, self.env['account.tax'])).product_variant_id
        combo = self.env['product.combo'].create({'name': "Opciones mixtas", 'combo_item_ids': [
            Command.create({'product_id': option.id}) for option in options]})
        self.assertTrue(head.cr_show_price_with_tax)
        head.write({'type': 'combo', 'combo_ids': [Command.set(combo.ids)]})
        self.assertFalse(head.cr_show_price_with_tax)

    def test_the_form_of_a_variant_hides_the_price_of_the_product(self):
        arch = self.env['product.product'].get_view(
            self.env.ref('product.product_normal_form_view').id, 'form')['arch']
        self.assertIn('<div name="cr_price_with_tax" invisible="1">', arch)
