import os
from unittest.mock import patch

from lxml import etree
from odoo import Command, fields
from odoo.tests import Form, tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae, fe_enums

XSD_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'xsd-4.4')


@tagged('post_install', '-at_install')
class TestTransactionType(TransactionCase):
    """TipoTransaccion of each line (v4.4): the list, the XML and the price of own use of goods."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.customer = cls.env['res.partner'].create({'name': 'Cliente de prueba', 'email': 'cliente@example.com'})
        cls.product = cls.env['product.product'].create({
            'name': 'Vino de prueba', 'list_price': 10000.0, 'standard_price': 4000.0, 'type': 'consu'})

    def _invoice(self, transaction_type=None):
        line = {'product_id': self.product.id, 'quantity': 2}
        if transaction_type:
            line['transaction_type'] = transaction_type
        return self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'invoice_line_ids': [(0, 0, line)]})

    def test_the_list_is_the_one_of_the_schema(self):
        """Our selection has the 13 codes of TipoTransaccionType, no more and no fewer."""
        tree = etree.parse(os.path.join(XSD_DIR, 'FacturaElectronica_V4.4.xsd'))
        xs = {'xs': 'http://www.w3.org/2001/XMLSchema'}
        enumeration = tree.xpath('//xs:simpleType[@name="TipoTransaccionType"]//xs:enumeration/@value', namespaces=xs)
        self.assertEqual([code for code, __ in fe_enums.TRANSACTION_TYPES], enumeration)

    def test_a_line_is_a_regular_sale_by_default(self):
        self.assertEqual(self._invoice().invoice_line_ids.transaction_type, '01')

    def test_the_xml_carries_the_type_after_the_unit(self):
        for tipo_documento in ('FE', 'NC', 'ND', 'FEC', 'FEE'):
            sb = api_facturae.StringBuilder()
            api_facturae.append_transaction_type(sb, tipo_documento, {'tipoTransaccion': '03'})
            self.assertEqual(str(sb), '<TipoTransaccion>03</TipoTransaccion>', tipo_documento)

    def test_the_ticket_has_no_type(self):
        """The ticket's schema has no TipoTransaccion in its lines."""
        sb = api_facturae.StringBuilder()
        api_facturae.append_transaction_type(sb, 'TE', {'tipoTransaccion': '03'})
        self.assertEqual(str(sb), '')

    def _line_xml(self, transaction_type, document='FE'):
        """The children of the <LineaDetalle> of the XML built for an invoice of the customer with one line of this
        type; signing and sending are intercepted."""
        cr = self.env.ref('base.cr')
        company = self.env.company
        group = self.env['account.tax.group'].create(
            {'name': "IVA de prueba", 'company_id': company.id, 'country_id': cr.id})
        iva = self.env['account.tax'].create({
            'name': "IVA de prueba", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01', 'iva_tax_code': '08',
            'tax_group_id': group.id, 'company_id': company.id, 'country_id': cr.id})
        juridica = self.env['identification.type'].search([('code', '=', '02')], limit=1)
        district = self.env['res.country.district'].search([], limit=1)
        address = {'district_id': district.id, 'county_id': district.county_id.id,
                   'state_id': district.county_id.state_id.id, 'identification_id': juridica.id}
        company.write({
            'account_fiscal_country_id': cr.id, 'frm_ws_ambiente': 'api-stag',
            'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'email': 'fe@example.com', 'street': "Calle 1",
            'activity_id': self.env['economic.activity'].search([], limit=1).id, **address})
        customer = self.env['res.partner'].create({
            'name': "Cliente de XML de prueba", 'vat': '3101000099', 'email': 'cliente@example.com',
            'street': "Calle 2", **address})
        product = self.env['product.product'].create({
            'name': "Vino de XML", 'type': 'consu', 'cabys_code': '2421200000100', 'list_price': 10000.0,
            'standard_price': 4000.0, 'taxes_id': [Command.set(iva.ids)]})
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': customer.id, 'tipo_documento': document,
            'number_electronic': '50628112600310112345600200001010000000009100000009',
            'sequence': '00200001010000000009', 'invoice_date': '2026-11-28',
            'invoice_line_ids': [Command.create({
                'product_id': product.id, 'name': product.name, 'quantity': 1, 'tax_ids': [Command.set(iva.ids)],
                'transaction_type': transaction_type})]})
        signed = []

        def sign(cert, password, xml):
            signed.append(xml)
            return xml.encode()

        with patch.object(api_facturae, 'sign_xml', side_effect=sign), \
                patch.object(api_facturae, 'get_token_hacienda',
                             side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.generate_and_send_invoice()
        self.assertEqual(len(signed), 1, invoice.einvoice_error_detail)
        line = etree.fromstring(signed[0].encode()).xpath('//*[local-name()="LineaDetalle"]')[0]
        return [node.xpath('local-name()') for node in line.iterchildren()], \
            {node.xpath('local-name()'): node.text for node in line.iterchildren()}

    def test_the_generated_xml_places_it_right_after_the_unit(self):
        names, values = self._line_xml('03')
        self.assertEqual(values['TipoTransaccion'], '03')
        self.assertEqual(names[names.index('UnidadMedida') + 1], 'TipoTransaccion')
        self.assertLess(names.index('TipoTransaccion'), names.index('PrecioUnitario'))
        self.assertEqual(float(values['PrecioUnitario']), 4000.0, "own use is priced at cost in the XML too")

    def test_own_use_taxed_is_priced_at_cost(self):
        """03: the price of the line is the product's cost, not its list price, and it stays so."""
        line = self._invoice('03').invoice_line_ids
        self.assertEqual(line.transaction_type, '03')
        self.assertEqual(line.price_unit, 4000.0)
        line.quantity = 5
        self.assertEqual(line.price_unit, 4000.0)

    def test_a_regular_sale_keeps_the_list_price(self):
        self.assertEqual(self._invoice().invoice_line_ids.price_unit, 10000.0)

    def test_own_use_cost_is_converted_to_the_currency_of_the_invoice(self):
        """The cost is in the company's currency: in an invoice in another currency the price is the converted cost."""
        company = self.env.company
        other = self.env['res.currency'].with_context(active_test=False).search(
            [('id', '!=', company.currency_id.id)], limit=1)
        other.active = True
        self.env['res.currency.rate'].create({
            'currency_id': other.id, 'company_id': company.id, 'name': '2026-01-01', 'rate': 2.0})
        invoice = self._invoice('03')
        invoice.currency_id = other
        invoice.invoice_date = '2026-11-28'
        line = invoice.invoice_line_ids
        line.transaction_type = '01'
        line.transaction_type = '03'
        self.assertAlmostEqual(line.price_unit, 8000.0, 2, "4000 of cost in the company's currency, rate 2")

    def test_changing_the_type_computes_the_price_again(self):
        line = self._invoice().invoice_line_ids
        line.price_unit = 1234.0
        line.transaction_type = '03'
        self.assertEqual(line.price_unit, 4000.0)
        line.transaction_type = '01'
        self.assertEqual(line.price_unit, 10000.0, "a price typed by hand does not survive a change of type")

    def test_a_price_typed_by_hand_survives_a_change_between_types_other_than_own_use(self):
        """MIG-289: 369 bottles at a price typed by hand showed the list price after the type was touched."""
        line = self._invoice().invoice_line_ids
        line.price_unit = 6500.0
        line.transaction_type = '02'
        self.assertEqual(line.price_unit, 6500.0)
        line.transaction_type = '01'
        self.assertEqual(line.price_unit, 6500.0)
        line.write({'transaction_type': '01'})
        self.assertEqual(line.price_unit, 6500.0)

    def test_a_price_typed_by_hand_survives_the_type_in_an_invoice_not_saved_yet(self):
        """The screen: product, price and quantity, then the type, in a line that does not exist yet."""
        form = Form(self.env['account.move'].with_context(default_move_type='out_invoice'))
        form.partner_id = self.customer
        with form.invoice_line_ids.new() as line:
            line.product_id = self.product
            line.price_unit = 6500.0
            line.quantity = 369
            line.transaction_type = '02'
            self.assertEqual(line.price_unit, 6500.0)
        invoice = form.save()
        self.assertEqual(invoice.invoice_line_ids.price_unit, 6500.0)

    def test_own_use_in_an_invoice_not_saved_yet_goes_to_cost_and_back(self):
        form = Form(self.env['account.move'].with_context(default_move_type='out_invoice'))
        form.partner_id = self.customer
        with form.invoice_line_ids.new() as line:
            line.product_id = self.product
            line.price_unit = 6500.0
            line.transaction_type = '03'
            self.assertEqual(line.price_unit, 4000.0)
            line.transaction_type = '01'
            self.assertEqual(line.price_unit, 10000.0)

    def test_the_labels_and_the_help_are_translated(self):
        """The .po entries need their model reference, or Odoo drops them silently."""
        self.env['res.lang']._activate_lang('es_CR')
        # Activating the language does not load the terms of the module: a clean database has none yet.
        self.env['ir.module.module'].search([('name', '=', 'cr_electronic_invoice')])._update_translations(
            'es_CR', overwrite=True)
        info = self.env['account.move.line'].with_context(lang='es_CR').fields_get(['transaction_type'])['transaction_type']
        self.assertEqual(dict(info['selection'])['03'], "Mercancía de autoconsumo gravado")
        self.assertEqual(dict(info['selection'])['13'], "Sin contraprestación a terceros")
        self.assertTrue(info['help'].startswith("TipoTransaccion de la línea"))
