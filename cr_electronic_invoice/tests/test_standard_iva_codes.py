from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestStandardIvaCodes(TransactionCase):
    """The VAT of the standard chart of accounts has no codes of the rate: the XML came out with «False» and «N/A»,
    invalid against the schema."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.group = cls.env['account.tax.group'].create(
            {'name': 'IVA de prueba', 'country_id': cls.env.ref('base.cr').id})

    def _tax(self, amount, **vals):
        return self.env['account.tax'].create({
            'name': f'IVA prueba {amount}', 'amount': amount, 'type_tax_use': 'sale',
            'country_id': self.env.ref('base.cr').id, 'tax_group_id': self.group.id, **vals})

    def test_the_general_rate_gets_its_codes(self):
        tax = self._tax(13)
        self.assertEqual((tax.tax_code, tax.iva_tax_code), ('01', '08'))

    def test_the_reduced_rates_get_theirs(self):
        self.assertEqual(self._tax(1).iva_tax_code, '02')
        self.assertEqual(self._tax(2).iva_tax_code, '03')
        self.assertEqual(self._tax(4).iva_tax_code, '04')

    def test_what_has_codes_or_is_not_a_rate_is_left_alone(self):
        self.assertEqual(self._tax(13, tax_code='02', iva_tax_code='99').iva_tax_code, '99')
        other = self._tax(10)
        self.assertFalse(other.tax_code)
        self.assertEqual(other.iva_tax_code, 'N/A')
        self.assertFalse(self._tax(13, type_tax_use='none').tax_code)
        purchase = self._tax(13, type_tax_use='purchase')
        self.assertFalse(purchase.tax_code, 'a purchase tax is not touched (the supplier import searches by code)')
        self.assertEqual(purchase.iva_tax_code, 'N/A')

    def test_the_taxes_of_a_database_without_codes_are_filled(self):
        tax = self._tax(13)
        tax.write({'tax_code': False, 'iva_tax_code': 'N/A'})
        purchase = self._tax(13, type_tax_use='purchase')
        self.env['account.tax'].search([('id', 'in', (tax | purchase).ids)])._cr_fill_iva_codes()
        self.assertEqual((tax.tax_code, tax.iva_tax_code), ('01', '08'))
        self.assertFalse(purchase.tax_code)
