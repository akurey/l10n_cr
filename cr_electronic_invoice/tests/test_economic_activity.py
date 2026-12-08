from lxml import etree

from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestIssuerEconomicActivity(TransactionCase):
    """The issuer activity is set when the document is made; opening it changes nothing."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.activities = cls.env['economic.activity'].create([
            {'code': '999901', 'name': 'Activity of the company'}, {'code': '999902', 'name': 'Another activity'}])
        cls.env.company.activity_id = cls.activities[0]
        cls.reader = cls.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Reader', 'login': 'activity_reader', 'group_ids': [Command.set([
                cls.env.ref('base.group_user').id, cls.env.ref('account.group_account_readonly').id])]})
        cls.invoice = cls.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': cls.env['res.partner'].create({'name': 'Customer'}).id})

    def test_a_new_invoice_takes_the_activity_of_the_company(self):
        self.assertEqual(self.invoice.economic_activity_id, self.activities[0])

    def test_reading_an_invoice_does_not_write_it(self):
        self.invoice.economic_activity_id = self.activities[1]
        self.env.flush_all()
        self.env.invalidate_all()
        values = self.invoice.with_user(self.reader).read(['economic_activities_ids', 'economic_activity_id'])
        self.assertEqual(values[0]['economic_activity_id'][0], self.activities[1].id)
        self.env.flush_all()
        self.assertEqual(self.invoice.economic_activity_id, self.activities[1])

    def test_an_empty_activity_is_filled_when_confirming(self):
        self.invoice.economic_activity_id = False
        self.invoice.invoice_line_ids = [Command.create({'name': 'Service', 'quantity': 1, 'price_unit': 100})]
        self.invoice.action_post()
        self.assertEqual(self.invoice.economic_activity_id, self.activities[0])

    def test_a_posted_document_without_activity_is_not_asked_for_one(self):
        """The form checks its required fields before any button: a posted document can't be completed anymore."""
        arch = self.env['account.move'].get_view(view_type='form')['arch']
        required = etree.fromstring(arch).xpath("//field[@name='economic_activity_id'][@required]")[0].get('required')
        self.assertTrue(required.startswith("state == 'draft' and "), required)
