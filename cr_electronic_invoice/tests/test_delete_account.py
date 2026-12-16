from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestDeleteAccount(TransactionCase):
    """An account nobody uses can be deleted. The settings used to declare the default expense
    account again as a company dependent field with no column, and deleting any account failed
    with 'column "expense_account_id" does not exist'."""

    def test_an_unused_account_is_deleted(self):
        account = self.env['account.account'].create({
            'name': 'Zzdelete', 'code': 'ZZ9001', 'account_type': 'expense'})
        account.unlink()
        self.assertFalse(account.exists())
