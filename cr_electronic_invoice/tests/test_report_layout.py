from lxml import html

from odoo import Command
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestReportLayout(TransactionCase):
    """The document layouts say what each document is, once."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env(context=dict(cls.env.context, lang='en_US'))
        partner = env['res.partner'].create({'name': "Cliente de prueba", 'lang': 'en_US'})
        line = {'name': "Línea de prueba", 'price_unit': 1000, 'tax_ids': []}
        cls.invoice = env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': partner.id, 'invoice_line_ids': [Command.create(line)]})
        cls.bill = env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': partner.id, 'invoice_date': '2026-01-15',
            'invoice_line_ids': [Command.create(line)]})

    def test_each_layout_draws_the_title_once(self):
        """Also the vendor bill, and the layouts this module leaves as Odoo has them."""
        documents = ((self.invoice, 'Draft Invoice'), (self.bill, 'Vendor Bill'))
        # A database may print invoices with a template of its own: this is about the standard one in each layout.
        self.patch(type(self.env['account.move']), '_get_name_invoice_report',
                   lambda move: 'account.report_invoice_document')
        for layout in ('standard', 'boxed', 'bold', 'striped', 'folder', 'wave', 'bubble'):
            view = self.env.ref('web.external_layout_%s' % layout, raise_if_not_found=False)
            if not view:
                continue
            self.env.company.external_report_layout_id = view
            for move, title in documents:
                with self.subTest(layout=layout, move_type=move.move_type):
                    content, __ = move.env['ir.actions.report']._render_qweb_html(
                        'account.account_invoices', move.ids)
                    titles = [' '.join(node.text_content().split())
                              for node in html.fromstring(content).xpath('//h2')]
                    self.assertEqual(len([found for found in titles if title in found]), 1, titles)
