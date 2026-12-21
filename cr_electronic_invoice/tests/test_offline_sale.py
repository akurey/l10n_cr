import datetime
from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae


@tagged('post_install', '-at_install')
class TestOfflineSale(TransactionCase):
    """A sale made without a connection: situation "without internet", the date of the sale, and one send."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cr = cls.env.ref('base.cr')
        company = cls.env.company
        juridica = cls.env['identification.type'].search([('code', '=', '02')], limit=1)
        district = cls.env['res.country.district'].search([], limit=1)
        address = {'district_id': district.id, 'county_id': district.county_id.id,
                   'state_id': district.county_id.state_id.id, 'identification_id': juridica.id}
        activity = cls.env['economic.activity'].search([], limit=1)
        company.write({
            'account_fiscal_country_id': cr.id, 'country_id': cr.id, 'frm_ws_ambiente': 'api-stag',
            'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'email': 'fe@example.com', 'phone': '22223333', 'street': "Calle 1", 'activity_id': activity.id,
            **address,
        })
        cls.journal = cls.env['account.journal'].create({'name': "Ventas sin señal", 'type': 'sale', 'code': 'OFFL'})
        cls.journal.TE_sequence_id = cls.env['ir.sequence'].create({'name': "TE", 'padding': 10})
        cls.product = cls.env['product.product'].create(
            {'name': "Producto de prueba", 'cabys_code': '2421200000100', 'taxes_id': [Command.clear()]})

    def _ticket(self, **values):
        ticket = self.env['account.move'].create({
            'move_type': 'out_invoice', 'journal_id': self.journal.id, 'tipo_documento': 'TE',
            'partner_id': self.env['res.partner'].create({'name': "Cliente de contado"}).id,
            'invoice_line_ids': [Command.create({'product_id': self.product.id, 'name': "Producto",
                                                 'price_unit': 100, 'quantity': 1})],
            **values,
        })
        ticket.action_post()
        return ticket

    def test_an_online_sale_keeps_the_normal_situation(self):
        ticket = self._ticket()
        self.assertEqual(ticket.number_electronic[41], '1')

    def test_an_offline_sale_is_issued_on_its_date_and_sent_once(self):
        # 23:50 in Costa Rica on 1 December is already 2 December in UTC
        ticket = self._ticket(invoice_date='2026-12-01',
                              cr_offline_sale_datetime=datetime.datetime(2026, 12, 2, 5, 50, 15))
        clave = ticket.number_electronic
        self.assertEqual(clave[3:9], '011226')
        self.assertEqual(clave[41], '3')

        with patch.object(api_facturae, 'sign_xml', side_effect=lambda cert, password, xml: xml.encode()), \
                patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'send_xml_fe', return_value={'status': 202, 'text': ''}) as send:
            ticket.generate_and_send_invoice()
            # the scheduled send finds it already at Hacienda
            self.env['account.move']._send_invoices_to_hacienda()

        self.assertEqual(send.call_count, 1, ticket.einvoice_error_detail)
        self.assertEqual(ticket.state_tributacion, 'procesando')
        self.assertEqual(ticket.number_electronic, clave)
        self.assertEqual(ticket.date_issuance, '2026-12-01T23:50:15-06:00')
        xml = etree.fromstring(send.call_args.args[3])
        self.assertEqual(xml.findtext('{*}Clave'), clave)
        self.assertEqual(xml.findtext('{*}FechaEmision'), '2026-12-01T23:50:15-06:00')
