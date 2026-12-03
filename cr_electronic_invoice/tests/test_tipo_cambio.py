from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae

WINE = '2421200000100'  # CABYS: wine of fresh grapes


@tagged('post_install', '-at_install')
class TestTipoCambio(TransactionCase):
    """TipoCambio must reflect the exchange rate actually stored on the document (invoice_currency_rate),
    not today's generic currency-table rate: whatever rate the document ends up with — however it got
    there — is what the XML sent to Hacienda has to follow."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cr = cls.env.ref('base.cr')
        company = cls.env.company
        # The demo company defaults to USD: a CR company's accounting currency is CRC, and USD has to be a
        # genuinely foreign currency for this test to exercise anything (otherwise "currency == company
        # currency" trivially always holds and TipoCambio is always 1 regardless of invoice_currency_rate).
        crc = cls.env.ref('base.CRC')
        crc.active = True
        company.currency_id = crc
        group = cls.env['account.tax.group'].create(
            {'name': "IVA de prueba", 'company_id': company.id, 'country_id': cr.id})
        cls.iva = cls.env['account.tax'].create({
            'name': "IVA de prueba", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01',
            'iva_tax_code': '08', 'tax_group_id': group.id,
            'company_id': company.id, 'country_id': cr.id,
        })
        juridica = cls.env['identification.type'].search([('code', '=', '02')], limit=1)
        district = cls.env['res.country.district'].search([], limit=1)
        address = {'district_id': district.id, 'county_id': district.county_id.id,
                   'state_id': district.county_id.state_id.id, 'identification_id': juridica.id}
        company.write({
            'account_fiscal_country_id': cr.id, 'frm_ws_ambiente': 'api-stag',
            'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'email': 'fe@example.com', 'street': "Calle 1",
            'activity_id': cls.env['economic.activity'].search([], limit=1).id, **address,
        })
        cls.customer = cls.env['res.partner'].create({
            'name': "Cliente de prueba", 'vat': '3101000099', 'email': 'cliente@example.com',
            'street': "Calle 2", **address,
        })
        cls.wine = cls.env['product.product'].create({
            'name': "Vino de prueba", 'type': 'consu', 'cabys_code': WINE,
            'taxes_id': [Command.set(cls.iva.ids)]})

        # A foreign currency with "today's" market rate on the generic currency table (1 CRC = 1/505 USD, i.e.
        # 1 USD = 505 CRC): this is what currency.rate would resolve to, and must NOT be what ends up as
        # TipoCambio once the document has its own invoice_currency_rate.
        cls.usd = cls.env.ref('base.USD')
        cls.usd.active = True
        cls.env['res.currency.rate'].create({
            'currency_id': cls.usd.id, 'company_id': company.id, 'name': '2026-01-01', 'rate': 1 / 505})

    def _tipo_cambio(self, currency=None, invoice_currency_rate=None):
        """Generates the XML of an invoice to the customer in the given currency (the company's by default),
        with invoice_currency_rate set to the given value (as account.move's own create() vals, not a
        follow-up write()): a core Odoo 19 bug, independent of this module (reproduces with a plain tax and
        no CR fields at all — see T04293), makes writing invoice_currency_rate on an *already created* move
        that has any tax line raise "The entry is not balanced." Setting it at creation time, as this helper
        does, sidesteps that unrelated bug while still exercising exactly what this fix is about: whatever
        rate ends up stored on the document is what must reach <TipoCambio>, not today's generic table rate.

        Signing and sending are intercepted. Returns the <TipoCambio> text found in the XML."""
        vals = {
            'move_type': 'out_invoice', 'partner_id': self.customer.id,
            'currency_id': (currency or self.env.company.currency_id).id,
            'number_electronic': '50628112600310112345600200001010000000009100000009',
            'sequence': '00200001010000000009', 'invoice_date': '2026-11-28',
            'invoice_line_ids': [Command.create({'product_id': self.wine.id, 'name': self.wine.name, 'quantity': 1,
                                                 'tax_ids': [Command.set(self.iva.ids)]})],
        }
        if invoice_currency_rate:
            vals['invoice_currency_rate'] = invoice_currency_rate
        invoice = self.env['account.move'].create(vals)
        signed = []

        def sign(cert, password, xml):
            signed.append(xml)
            return xml.encode()

        with patch.object(api_facturae, 'sign_xml', side_effect=sign), \
                patch.object(api_facturae, 'get_token_hacienda',
                             side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.generate_and_send_invoice()
        self.assertEqual(len(signed), 1, invoice.einvoice_error_detail)
        node = etree.fromstring(signed[0].encode()).xpath('//*[local-name()="TipoCambio"]')[0]
        return node.text

    def test_a_rate_different_from_the_generic_table_is_used(self):
        """The invoice is in USD with invoice_currency_rate set to 530 CRC per USD (the rate actually posted
        on the document), while the generic currency table still has today's market rate of 505: TipoCambio
        must follow the 530 stored on the document, not the 505 of the table.

        invoice_currency_rate is documented (account.move) as "Currency rate from company currency to
        document currency": for a CRC company and a USD document it's a SMALL number (how many USD one CRC
        buys, ~1/530), not the familiar "530 CRC per USD" quote — the same convention get_currency_rate()/
        refresh_invoice_currency_rate() use, and the same one currency.rate itself follows."""
        tipo_cambio = self._tipo_cambio(currency=self.usd, invoice_currency_rate=1.0 / 530)
        self.assertEqual(float(tipo_cambio), round(1.0 / (1.0 / 530), 5))
        self.assertNotEqual(float(tipo_cambio), round(1.0 / (1.0 / 505), 5), "not the generic table's rate")

    def test_an_invoice_in_the_company_currency_keeps_a_tipo_cambio_of_1(self):
        tipo_cambio = self._tipo_cambio()
        self.assertEqual(float(tipo_cambio), 1)
