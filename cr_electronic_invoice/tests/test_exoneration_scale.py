from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestExonerationScale(TransactionCase):
    """EINV-10: the exoneration is the exonerated tax, in the scale of the tax (points of the IVA, from 0 to its rate):
    with a 13 % IVA, 13 exonerates all of it and 10.4 is 80 % of it. The customer's value is information."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        costa_rica = cls.env.ref('base.cr')
        group = cls.env['account.tax.group'].create(
            {'name': "IVA de prueba", 'company_id': company.id, 'country_id': costa_rica.id})
        cls.iva = cls.env['account.tax'].create({
            'name': "IVA de prueba", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01', 'iva_tax_code': '08',
            'tax_group_id': group.id, 'company_id': company.id, 'country_id': costa_rica.id,
        })

    def _exonerated(self, points):
        tax = self.iva.copy({'name': f"IVA exonerado {points}", 'has_exoneration': True, 'tax_root': self.iva.id})
        tax.percentage_exoneration = points
        tax.tax_compute_exoneration()
        return tax

    def test_the_exonerated_tax_is_what_is_left_of_the_iva(self):
        for points, left in ((13, 0), (10.4, 2.6), (6.5, 6.5), (1.3, 11.7)):
            tax = self._exonerated(points)
            self.assertEqual((tax.percentage_exoneration, round(tax.amount, 2)), (points, left), points)

    def test_more_than_the_rate_of_the_tax_is_refused(self):
        for points in (13.01, 20, 80, 100):
            with self.assertRaises(UserError, msg=points):
                self._exonerated(points)

    def test_the_customer_value_changes_no_tax(self):
        """It is shown and asked for the exoneration, as it comes from Hacienda; the taxes of the lines decide."""
        tax = self._exonerated(10.4)
        customer = self.env['res.partner'].create({'name': "Cliente exonerado de prueba", 'percentage_exoneration': 100})
        customer.percentage_exoneration = 13
        self.assertEqual((tax.percentage_exoneration, round(tax.amount, 2)), (10.4, 2.6))
