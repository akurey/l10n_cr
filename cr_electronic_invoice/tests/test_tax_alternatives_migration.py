import importlib.util
import os

from odoo.fields import Command
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'migrations', '19.0.1.9.34', 'post-migrate.py')


def migration():
    spec = importlib.util.spec_from_file_location('cr_electronic_invoice_post_migrate_19_0_1_9_34', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged('post_install', '-at_install')
class TestTaxAlternativesMigration(TransactionCase):
    """19.0.1.9.34 removes the replacements of non-domestic taxes, only in Costa Rican companies."""

    def setUp(self):
        super().setUp()
        position = self.env['account.fiscal.position'].create({
            'name': 'Abroad', 'country_id': self.env.ref('base.us').id})
        self.other = self._tax('Other')
        self.domestic = self._tax('Domestic', replacing_tax_ids=[Command.set(self.other.ids)])
        self.copy = self._tax('Copy', replacing_tax_ids=[Command.set(self.other.ids)],
                              fiscal_position_ids=[Command.set(position.ids)])

    def _tax(self, name, **values):
        return self.env['account.tax'].create({'name': f'Migration {name}', 'amount': 1.0, **values})

    def _migrate(self, country):
        self.env.flush_all()
        self.env.cr.execute('UPDATE res_company SET account_fiscal_country_id = %s WHERE id = %s',
                            (self.env.ref(country).id, self.env.company.id))
        migration().migrate(self.env.cr, '19.0.1.9.33')
        self.env.invalidate_all()

    def test_a_costa_rican_company_keeps_only_the_domestic_replacements(self):
        self._migrate('base.cr')
        self.assertFalse(self.copy.replacing_tax_ids)
        self.assertEqual(self.domestic.replacing_tax_ids, self.other)

    def test_a_company_of_another_country_is_left_alone(self):
        self._migrate('base.us')
        self.assertEqual(self.copy.replacing_tax_ids, self.other)
        self.assertEqual(self.domestic.replacing_tax_ids, self.other)
