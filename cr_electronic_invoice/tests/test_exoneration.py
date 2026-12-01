from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae
from ..models.account_move import EXONERATION_FISCAL_POSITION

WINE = '2421200000100'  # CABYS: wine of fresh grapes
DELIVERY = '6803000000000'  # CABYS: local delivery services
LAPTOP = '4524100000100'  # CABYS of the test laptop (a test value)
KEY = '50627112600310112345600200001010000000008100000008'  # electronic key of the test invoice


@tagged('post_install', '-at_install')
class TestExoneration(TransactionCase):
    """EINV-10: the exonerated tax, in the scale of the tax, goes to Hacienda as it is; the data the authorization needs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        cr = cls.env.ref('base.cr')
        group = cls.env['account.tax.group'].create(
            {'name': "IVA de prueba", 'company_id': company.id, 'country_id': cr.id})
        cls.iva = cls.env['account.tax'].create({
            'name': "IVA de prueba", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01', 'iva_tax_code': '08',
            'tax_group_id': group.id, 'company_id': company.id, 'country_id': cr.id,
        })
        cls.service = cls.env['account.tax'].create({
            'name': "Servicio de prueba", 'amount': 10, 'type_tax_use': 'sale', 'tax_code': 'service',
            'tax_group_id': group.id, 'company_id': company.id, 'country_id': cr.id,
        })
        cls.position = cls.env['account.fiscal.position'].create(
            {'name': EXONERATION_FISCAL_POSITION, 'company_id': company.id})
        cls.customer = cls.env['res.partner'].create({
            'name': "Cliente exonerado de prueba", 'percentage_exoneration': 6.5,
        })
        cls.wine = cls.env['product.product'].create(
            {'name': "Vino de prueba", 'cabys_code': WINE, 'taxes_id': [Command.set(cls.iva.ids)]})
        cls.delivery = cls.env['product.product'].create(
            {'name': "Envío de prueba", 'cabys_code': DELIVERY, 'taxes_id': [Command.set(cls.iva.ids)]})
        cls.env['account.journal'].create({'name': "Ventas exoneración", 'type': 'sale', 'code': 'TEXO'})
        cls.costa_rica, cls.group = cr, group

    def _exonerated(self, points):
        """The exonerated tax of `points` of the IVA (13 = all of it, 6.5 = half), made by hand as the accountant does."""
        tax = self.iva.copy({'name': f"IVA exonerado {points}", 'has_exoneration': True, 'tax_root': self.iva.id})
        tax.percentage_exoneration = points
        tax.tax_compute_exoneration()
        return tax













    def _free_trade_zone(self, **vals):
        """A Free Trade Zone company (authorization type 08), exonerated in full."""
        return self.env['res.partner'].create({
            'name': "Empresa de zona franca de prueba", 'percentage_exoneration': 13,
            'type_exoneration': self.env.ref('cr_electronic_invoice.AutEx_8').id, 'exoneration_number': 'ZF-0001',
            'exoneration_issuer': self.env['issuer.ex'].search([], limit=1).id, 'date_issue': '2026-01-15',
            'date_expiration': '2027-12-31', 'exoneration_article': '20', 'exoneration_clause': '1', **vals})




    def test_the_xml_of_a_free_trade_zone_invoice(self):
        """The document Hacienda gets: the exonerated line carries the type 08 exoneration (its issue date, the whole
        13 % and its amount); a line with the full IVA carries none."""
        laptop = self.env['product.product'].create(
            {'name': "Portátil de prueba", 'cabys_code': LAPTOP, 'taxes_id': [Command.set(self.iva.ids)]})
        juridica = self.env['identification.type'].search([('code', '=', '02')], limit=1)
        free_zone = self._free_trade_zone(exoneration_article='20', exoneration_clause='1',
                                          vat='3101000099', identification_id=juridica.id)
        district = self.env['res.country.district'].search([], limit=1)
        self.env.company.write({
            'account_fiscal_country_id': self.costa_rica.id, 'frm_ws_ambiente': 'api-stag',
            'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'identification_id': juridica.id, 'email': 'fe@example.com', 'street': "Calle 1",
            'activity_id': self.env['economic.activity'].search([], limit=1).id, 'district_id': district.id,
            'county_id': district.county_id.id, 'state_id': district.county_id.state_id.id,
        })
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': free_zone.id, 'tipo_documento': 'FE', 'number_electronic': KEY,
            'sequence': '00200001010000000008', 'invoice_date': '2026-11-27',
            'invoice_line_ids': [
                Command.create({'product_id': laptop.id, 'name': "Portátil", 'price_unit': 1000,
                                'tax_ids': [Command.set(self._exonerated(13).ids)]}),
                Command.create({'product_id': self.wine.id, 'name': "Vino", 'price_unit': 100,
                                'tax_ids': [Command.set(self.iva.ids)]}),
            ],
        })
        signed = []

        def sign(cert, password, xml):
            signed.append(xml)
            return xml.encode()

        with patch.object(api_facturae, 'sign_xml', side_effect=sign), \
                patch.object(api_facturae, 'get_token_hacienda',
                             side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.generate_and_send_invoice()
        self.assertEqual(len(signed), 1, invoice.einvoice_error_detail)
        document = etree.fromstring(signed[0].encode())
        laptop_line, wine_line = document.xpath('//*[local-name()="LineaDetalle"]')

        def value(node, path):
            return node.xpath('string(.//*[local-name()="%s"])' % path)

        self.assertEqual(value(laptop_line, 'CodigoCABYS'), LAPTOP)
        self.assertEqual(value(laptop_line, 'TipoDocumentoEX1'), '08')
        self.assertEqual(value(laptop_line, 'NumeroDocumento'), 'ZF-0001')
        self.assertEqual(value(laptop_line, 'FechaEmisionEX'), '2026-01-15T00:00:00-06:00')
        self.assertEqual(value(laptop_line, 'TarifaExonerada'), '13', "the whole 13 %")
        self.assertEqual(float(value(laptop_line, 'Monto')), 130)
        self.assertEqual(float(value(laptop_line, 'MontoExoneracion')), 130)
        self.assertEqual(float(value(laptop_line, 'ImpuestoNeto')), 0)
        self.assertEqual(value(wine_line, 'CodigoCABYS'), WINE)
        self.assertFalse(wine_line.xpath('.//*[local-name()="Exoneracion"]'), "the wine carries the full IVA")
        self.assertEqual(float(value(wine_line, 'Tarifa')), 13)
        self.assertEqual(float(value(wine_line, 'ImpuestoNeto')), 13, "the full IVA")

    def test_other_authorizations_still_need_an_expiration_date(self):
        self.customer.write({
            'type_exoneration': self.env.ref('cr_electronic_invoice.AutEx_1').id, 'exoneration_number': 'AL-0001',
            'exoneration_issuer': self.env['issuer.ex'].search([], limit=1).id, 'date_issue': '2026-01-15'})
        invoice = self.env['account.move'].new({'move_type': 'out_invoice', 'partner_id': self.customer.id})
        self.assertEqual(invoice.with_context(lang='en_US')._cr_exoneration_missing_fields(), ["Expiration Date"],
                         "a type 01 cites no article or clause")

    def test_types_02_03_and_08_need_the_article_and_clause_of_the_law(self):
        """The XML cites them for these types: without them the document cannot be built."""
        for xmlid in ('AutEx_2', 'AutEx_3', 'AutEx_8'):
            customer = self._free_trade_zone(
                type_exoneration=self.env.ref(f'cr_electronic_invoice.{xmlid}').id, date_expiration='2027-12-31',
                exoneration_article=False, exoneration_clause=False)
            invoice = self.env['account.move'].new({'move_type': 'out_invoice', 'partner_id': customer.id})
            self.assertEqual(invoice.with_context(lang='en_US')._cr_exoneration_missing_fields(),
                             ["Exoneration Article", "Exoneration Clause"], xmlid)
            self.assertEqual(invoice.with_context(lang='es_CR')._cr_exoneration_missing_fields(),
                             ["Artículo de la exoneración", "Inciso de la exoneración"],
                             "the customer reads it in Spanish")
            customer.exoneration_article = '20'
            self.assertEqual(invoice.with_context(lang='en_US')._cr_exoneration_missing_fields(),
                             ["Exoneration Clause"], xmlid)

    def test_the_send_cron_reports_what_a_posted_document_lacks(self):
        """A document posted before the article and clause were required: the cron leaves it in error saying
        which customer fields are missing (fixed on the customer, then «Retry Sending»), and goes on with the next
        document of the batch."""
        self.env.company.write({'frm_ws_ambiente': 'api-stag',
                                'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365)})
        lacking = self.env['account.move'].create({
            'move_type': 'out_invoice', 'fiscal_position_id': self.position.id, 'tipo_documento': 'FE',
            'partner_id': self._free_trade_zone(exoneration_article=False, exoneration_clause=False).id,
            'sequence': '00100001010000000001', 'number_electronic': '5062711260031011234560010000101' + '0' * 19,
        })
        complete = self.env['account.move'].create({
            'move_type': 'out_invoice', 'fiscal_position_id': self.position.id, 'tipo_documento': 'FE',
            'partner_id': self._free_trade_zone().id,
            'sequence': '00100001010000000002', 'number_electronic': '5062711260031011234560010000102' + '0' * 19,
        })
        self.assertTrue(lacking.show_exoneration and complete.show_exoneration)
        # The XML of the complete one is not built here: reaching it is what shows the batch went on.
        with patch.object(api_facturae, 'gen_xml_v4_4', side_effect=RuntimeError('stop here')) as gen_xml:
            self.env['account.move'].generate_and_send_invoices((lacking | complete).with_context(lang='en_US'))
        self.assertEqual(lacking.state_tributacion, 'error')
        self.assertIn("Exoneration Article, Exoneration Clause", lacking.einvoice_error_detail)
        self.assertFalse(lacking.xml_comprobante, "nothing was built or sent")
        self.assertEqual(gen_xml.call_count, 1)
        self.assertEqual(gen_xml.call_args.args[0], complete, "the next document of the batch is still built")

    def _summary_of(self, partner, lines, number, document='FE'):
        """The TotalDesgloseImpuesto elements and the TotalImpuesto of the XML built for a document (FE, FEE or
        FEC, where the partner is the supplier that issues it) with these (product, price, taxes) lines; signing
        and sending are intercepted."""
        juridica = self.env['identification.type'].search([('code', '=', '02')], limit=1)
        district = self.env['res.country.district'].search([], limit=1)
        self.env.company.write({
            'account_fiscal_country_id': self.costa_rica.id, 'frm_ws_ambiente': 'api-stag',
            'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'identification_id': juridica.id, 'email': 'fe@example.com', 'street': "Calle 1",
            'activity_id': self.env['economic.activity'].search([], limit=1).id, 'district_id': district.id,
            'county_id': district.county_id.id, 'state_id': district.county_id.state_id.id,
        })
        # An exonerated customer, as its form marks it: the breakdown used to be left out for these
        partner.write({'vat': '3101000099', 'identification_id': juridica.id, 'has_exoneration': True,
                       'email': 'cliente@example.com', 'street': "Calle 2", 'district_id': district.id,
                       'county_id': district.county_id.id, 'state_id': district.county_id.state_id.id})
        invoice = self.env['account.move'].create({
            'move_type': 'in_invoice' if document == 'FEC' else 'out_invoice', 'partner_id': partner.id,
            'tipo_documento': document,
            'number_electronic': '5062711260031011234560020000101000000000%d100000008' % number,
            'sequence': '0020000101000000000%d' % number, 'invoice_date': '2026-11-27',
            'invoice_line_ids': [Command.create({'product_id': product.id, 'name': product.name,
                                                 'price_unit': price, 'tax_ids': [Command.set(taxes.ids)]})
                                 for product, price, taxes in lines],
        })
        signed = []

        def sign(cert, password, xml):
            signed.append(xml)
            return xml.encode()

        with patch.object(api_facturae, 'sign_xml', side_effect=sign), \
                patch.object(api_facturae, 'get_token_hacienda',
                             side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.generate_and_send_invoice()
        self.assertEqual(len(signed), 1, repr(invoice.einvoice_error_detail))
        summary = etree.fromstring(signed[0].encode()).xpath('//*[local-name()="ResumenFactura"]')[0]

        def value(node, name):
            return node.xpath('string(*[local-name()="%s"])' % name)

        breakdown = [(value(tax, 'Codigo'), value(tax, 'CodigoTarifaIVA'), float(value(tax, 'TotalMontoImpuesto')))
                     for tax in summary.xpath('*[local-name()="TotalDesgloseImpuesto"]')]
        return breakdown, float(value(summary, 'TotalImpuesto'))

    def test_the_tax_breakdown_holds_the_tax_charged(self):
        """Hacienda rejects (-487) a document whose lines charge IVA without TotalDesgloseImpuesto, exoneration or
        not. The breakdown holds the IVA charged, net of the exoneration, so it adds up to TotalImpuesto."""
        laptop = self.env['product.product'].create(
            {'name': "Portátil de prueba", 'cabys_code': LAPTOP, 'taxes_id': [Command.set(self.iva.ids)]})
        free_zone = self._free_trade_zone(exoneration_article='20', exoneration_clause='1')
        exonerated = self._exonerated(13)
        mixed = self._summary_of(free_zone, [(laptop, 1000, exonerated), (self.delivery, 500, self.iva)], 1)
        self.assertEqual(mixed, ([('01', '08', 65.0)], 65.0), "only the delivery charges IVA")
        self.assertEqual(self._summary_of(free_zone, [(laptop, 1000, exonerated)], 2), ([], 0.0),
                         "a document exonerated in full charges no tax: no breakdown, as Hacienda accepts it")
        self.customer.write({
            'type_exoneration': self.env.ref('cr_electronic_invoice.AutEx_1').id, 'exoneration_number': 'AL-0001',
            'exoneration_issuer': self.env['issuer.ex'].search([], limit=1).id, 'date_issue': '2026-01-15',
            'date_expiration': '2027-01-15'})
        half = self._summary_of(self.customer, [(self.wine, 1000, self._exonerated(6.5))], 3)
        self.assertEqual(half, ([('01', '08', 65.0)], 65.0), "half of the 13 % IVA is charged")

    def test_the_tax_breakdown_of_a_purchase_invoice(self):
        """An FEC: the company that receives it is the exonerated one; the breakdown follows the same rule."""
        laptop = self.env['product.product'].create(
            {'name': "Portátil de prueba", 'cabys_code': LAPTOP, 'taxes_id': [Command.set(self.iva.ids)]})
        free_zone = self._free_trade_zone(exoneration_article='20', exoneration_clause='1')
        self.env.company.partner_id.write({
            'has_exoneration': True, 'type_exoneration': free_zone.type_exoneration.id,
            'exoneration_number': 'ZF-0001', 'exoneration_issuer': free_zone.exoneration_issuer.id,
            'date_issue': '2026-01-15', 'exoneration_article': '20', 'exoneration_clause': '1'})
        supplier = self.env['res.partner'].create({'name': "Proveedor de prueba"})
        full, half = self._exonerated(13), self._exonerated(6.5)
        self.assertEqual(self._summary_of(supplier, [(laptop, 1000, full), (self.delivery, 500, self.iva)], 4,
                                          'FEC'), ([('01', '08', 65.0)], 65.0), "mixed")
        self.assertEqual(self._summary_of(supplier, [(self.wine, 1000, half)], 5, 'FEC'),
                         ([('01', '08', 65.0)], 65.0), "partial")
        self.assertEqual(self._summary_of(supplier, [(laptop, 1000, full)], 6, 'FEC'), ([], 0.0), "complete")

    def test_the_tax_breakdown_of_an_export_keeps_the_zero_rate(self):
        """An FEE carries no exoneration; a code at 0 % because of its rate keeps its breakdown, as it always did."""
        zero = self.iva.copy({'name': "IVA 0 % de prueba", 'amount': 0, 'iva_tax_code': '01'})
        customer = self.env['res.partner'].create({'name': "Cliente del exterior de prueba"})
        mixed = self._summary_of(customer, [(self.delivery, 500, zero), (self.wine, 1000, self.iva)], 7, 'FEE')
        self.assertEqual(mixed, ([('01', '01', 0.0), ('01', '08', 130.0)], 130.0))
        self.assertEqual(self._summary_of(customer, [(self.delivery, 500, zero)], 8, 'FEE'),
                         ([('01', '01', 0.0)], 0.0), "an export at 0 % still carries its breakdown")
