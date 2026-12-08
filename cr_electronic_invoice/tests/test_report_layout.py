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
        cls.invoice = env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': env['res.partner'].create({'name': "Cliente de prueba", 'lang': 'en_US'}).id,
            'invoice_line_ids': [Command.create({'name': "Línea de prueba", 'price_unit': 1000, 'tax_ids': []})],
        })

    def test_each_layout_draws_the_title_once(self):
        for layout in ('standard', 'boxed', 'bold', 'striped'):
            with self.subTest(layout=layout):
                self.env.company.external_report_layout_id = self.env.ref('web.external_layout_%s' % layout)
                content, __ = self.invoice.env['ir.actions.report']._render_qweb_html(
                    'account.account_invoices', self.invoice.ids)
                titles = [' '.join(node.text_content().split())
                          for node in html.fromstring(content).xpath('//h2')]
                self.assertEqual(len([title for title in titles if 'Draft Invoice' in title]), 1, titles)
