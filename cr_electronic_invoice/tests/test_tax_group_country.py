import importlib.util
import os

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'migrations', '19.0.1.9.10', 'pre-migrate.py')


def migration():
    spec = importlib.util.spec_from_file_location('cr_electronic_invoice_pre_migrate_19_0_1_9_10', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged('post_install', '-at_install')
class TestTaxGroupCountry(TransactionCase):
    """data/account_tax_data.xml used to leave account.tax.group's country_id to its default (computed from
    whichever company is active at creation/update time), while every account.tax it created pinned
    country_id to Costa Rica explicitly. On a company that was not (yet) configured as Costa Rica, the group
    ended up with a different country than the taxes using it, and account.tax's own constraint
    ("The tax group must have the same country_id as the tax using it.") aborted the file's loading - on
    install and on update alike (T04295)."""

    def setUp(self):
        super().setUp()
        if not self.env.ref('cr_electronic_invoice.iva_tax_13', raise_if_not_found=False):
            # Odoo deletes the module's taxes when the database's first chart of accounts is not Costa Rica's
            self.skipTest("the module's taxes are not in this database (its first chart is not CR's)")

    def test_tax_groups_are_pinned_to_costa_rica(self):
        """The fix: every tax group the module ships pins country_id, same as its taxes already did."""
        cr = self.env.ref('base.cr')
        groups = self.env['ir.model.data'].search([
            ('module', '=', 'cr_electronic_invoice'), ('model', '=', 'account.tax.group'),
        ]).mapped(lambda d: self.env[d.model].browse(d.res_id))
        self.assertTrue(groups)
        self.assertTrue(all(group.country_id == cr for group in groups))

    def test_migration_repairs_a_diverged_tax_group(self):
        """A tax group that diverged (e.g. created while the company was not yet Costa Rica, or became
        another country because another localization's chart template was applied) is repaired, so the
        taxes using it do not fail account.tax's country_id constraint the next time something writes to
        them."""
        group = self.env.ref('cr_electronic_invoice.tax_group_IVA13')
        other_country = self.env.ref('base.us')
        group.sudo().write({'country_id': other_country.id})
        group.flush_recordset(['country_id'])  # the migration reads/writes the table directly, below the ORM cache
        self.assertEqual(group.country_id, other_country)

        migration().migrate(self.env.cr, '19.0.1.9.9')
        group.invalidate_recordset(['country_id'])

        self.assertEqual(group.country_id, self.env.ref('base.cr'))
