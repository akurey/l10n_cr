from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae
from ..models.account_move import EXONERATION_FISCAL_POSITION

CABYS = '4524100000100'  # CABYS of the test product (a test value)
TARIFF = '847130000000'  # tariff heading of the exported test product


@tagged('post_install', '-at_install')
class TestFiscalPositions(TransactionCase):
    """A new Costa Rican company gets the positions of the sales without VAT, and each one sends the right XML."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cr = cls.env.ref('base.cr')
        company = cls.env['res.company'].create(
            {'name': "Empresa de posiciones de prueba", 'country_id': cr.id, 'currency_id': cls.env.ref('base.CRC').id})
        cls.env.user.write({'company_ids': [Command.link(company.id)], 'company_id': company.id})
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=[company.id]))
        cls.company = company.with_env(cls.env)
        cls.env['account.chart.template'].try_loading('cr', cls.company, install_demo=False)
        cls.juridica = cls.env['identification.type'].search([('code', '=', '02')], limit=1)
        cls.iva = cls.env['account.tax'].search([
            ('company_id', '=', company.id), ('type_tax_use', '=', 'sale'), ('amount', '=', 13),
            ('has_exoneration', '=', False), ('original_tax_ids', '=', False)], limit=1)
        cls.product = cls.env['product.product'].create({
            'name': "Portátil de prueba", 'cabys_code': CABYS, 'tariff_head': TARIFF, 'list_price': 1000,
            'taxes_id': [Command.set(cls.iva.ids)]})

    def _position(self, name):
        return self.env['account.fiscal.position'].with_context(lang='en_US').search(
            [('company_id', '=', self.company.id), ('name', '=', name)])

    def _new_company(self, name):
        company = self.env['res.company'].create({'name': name, 'country_id': self.env.ref('base.cr').id})
        self.env['account.chart.template'].try_loading('cr', company, install_demo=False)
        return company

    def test_the_positions_are_read_in_spanish_and_in_english(self):
        self.env['res.lang']._activate_lang('es_CR')
        company = self._new_company("Empresa en español")
        positions = self.env['account.fiscal.position'].with_context(lang='en_US')
        for english, spanish in (('Exempt', 'Exento'), ('Export', 'Exportación')):
            position = positions.search([('company_id', '=', company.id), ('name', '=', english)])
            self.assertEqual(len(position), 1, english)
            self.assertEqual(position.with_context(lang='es_CR').name, spanish)

    def test_english_positions_of_an_existing_database_are_kept(self):
        """Positions written only in English, their tax under another name: neither repeated nor renamed."""
        self.env['res.lang']._activate_lang('es_CR')
        positions = self.env['account.fiscal.position'].with_context(lang='en_US', active_test=False)
        mine = positions.search([('company_id', '=', self.company.id), ('name', 'in', ('Exempt', 'Export'))])
        taxes = mine.tax_ids
        for position in mine:
            position.update_field_translations('name', {'es_CR': position.name})
        for tax in taxes:
            tax.with_context(lang='en_US').name = "%s (before)" % tax.name
        before = positions.search([('company_id', '=', self.company.id)])
        names = [(position.name, position.with_context(lang='es_CR').name) for position in before]
        self.env['account.fiscal.position']._cr_ensure_positions(self.company)
        self.env['account.chart.template']._post_load_data('cr', self.company, {})
        after = positions.search([('company_id', '=', self.company.id)])
        self.assertEqual(after, before)
        self.assertEqual([(position.name, position.with_context(lang='es_CR').name) for position in after], names)

    def _customer(self, **vals):
        return self.env['res.partner'].create({
            'name': "Cliente de prueba", 'vat': '3101000099', 'identification_id': self.juridica.id,
            'email': 'cliente@example.com', **vals})

    def test_the_chart_of_a_new_company_brings_the_three_positions(self):
        for name in ('Exempt', 'Export', EXONERATION_FISCAL_POSITION):
            self.assertEqual(len(self._position(name)), 1, name)
        exempt = self._position('Exempt').map_tax(self.iva)
        self.assertEqual((exempt.amount, exempt.tax_code), (0, '00'))
        export = self._position('Export').map_tax(self.iva)
        self.assertEqual((export.amount, export.tax_code, export.iva_tax_code), (0, '01', '01'))
        exonerated = self._position(EXONERATION_FISCAL_POSITION).map_tax(self.iva)
        self.assertEqual((exonerated.amount, exonerated.has_exoneration, exonerated.tax_root), (0, True, self.iva))
        self.assertEqual(self.env['account.fiscal.position'].browse().map_tax(self.iva), self.iva)
        self.assertFalse((exempt | export | exonerated).filtered(lambda tax: not tax.fiscal_position_ids),
                         "none is offered without its position")

    def test_the_positions_a_company_has_are_kept(self):
        positions = self.env['account.fiscal.position'].search([('company_id', '=', self.company.id)])
        taxes = self.env['account.tax'].search([('company_id', '=', self.company.id)])
        self._position('Exempt').write({'name': "Sin impuesto"})  # found by what it maps to, whatever its name
        self._position('Export').active = False
        self.env['account.fiscal.position']._cr_ensure_positions(self.company)
        self.env['account.chart.template']._post_load_data('cr', self.company, {})
        search = self.env['account.fiscal.position'].with_context(active_test=False).search
        self.assertEqual(search([('company_id', '=', self.company.id)]), positions)
        self.assertEqual(self.env['account.tax'].search([('company_id', '=', self.company.id)]), taxes)

    def test_a_position_of_the_company_with_its_own_tax_is_not_replaced(self):
        """A position typed by hand, still without taxes, is found by its name."""
        other = self.env['res.company'].create(
            {'name': "Empresa con posiciones propias", 'country_id': self.env.ref('base.cr').id})
        own = self.env['account.fiscal.position'].create({'name': "Exento", 'company_id': other.id})
        group = self.env['account.tax.group'].create(
            {'name': "IVA propio", 'company_id': other.id, 'country_id': self.env.ref('base.cr').id})
        self.env['account.tax'].create({
            'name': "IVA propio", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01', 'iva_tax_code': '08',
            'company_id': other.id, 'country_id': self.env.ref('base.cr').id, 'tax_group_id': group.id})
        self.env['account.fiscal.position']._cr_ensure_positions(other)
        positions = self.env['account.fiscal.position'].search([('company_id', '=', other.id)])
        self.assertIn(own, positions)
        self.assertFalse(own.tax_ids)
        self.assertEqual(len(positions), 3, "its own exempt one, plus export and exoneration")
        # its 0 % is totalled in a group of its own, not in the one of the VAT it replaces
        export = positions.with_context(lang='en_US').filtered(lambda position: position.name == 'Export').tax_ids
        self.assertEqual(export.tax_group_id.company_id, other)
        self.assertNotEqual(export.tax_group_id, group)

    def test_the_tax_groups_are_the_company_own_without_the_module_ones(self):
        """Loading a chart of accounts removes the groups of the module's data."""
        self.env['ir.model.data'].search([
            ('module', '=', 'cr_electronic_invoice'), ('name', 'in', ('tax_group_Exento', 'tax_group_IVA0'))]).unlink()
        other = self.env['res.company'].create(
            {'name': "Empresa sin grupos del módulo", 'country_id': self.env.ref('base.cr').id})
        self.env['account.chart.template'].try_loading('cr', other, install_demo=False)
        positions = self.env['account.fiscal.position'].with_context(lang='en_US')
        for position, group in (('Exempt', 'Exento'), ('Export', 'IVA 0%')):
            taxes = positions.search([('company_id', '=', other.id), ('name', '=', position)]).tax_ids
            found = taxes.tax_group_id.with_context(lang='en_US')
            self.assertEqual((found.name, found.company_id), (group, other), position)

    def test_a_vat_without_codes_gets_them_before_the_positions(self):
        other = self.env['res.company'].create(
            {'name': "Empresa sin códigos", 'country_id': self.env.ref('base.cr').id})
        group = self.env['account.tax.group'].create(
            {'name': "IVA sin códigos", 'company_id': other.id, 'country_id': self.env.ref('base.cr').id})
        iva = self.env['account.tax'].create({
            'name': "IVA sin códigos", 'amount': 13, 'type_tax_use': 'sale', 'company_id': other.id,
            'country_id': self.env.ref('base.cr').id, 'tax_group_id': group.id})
        iva.write({'tax_code': False, 'iva_tax_code': False})
        self.env['account.fiscal.position']._cr_ensure_positions(other)
        self.assertEqual(iva.tax_code, '01')
        self.assertEqual(self.env['account.fiscal.position'].search_count([('company_id', '=', other.id)]), 3)

    def _xml_of_a_sale(self, position, customer, document_type, number, tariff_head=False):
        district = self.env['res.country.district'].search([], limit=1)
        self.company.write({
            'frm_ws_ambiente': 'api-stag', 'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'identification_id': self.juridica.id, 'email': 'fe@example.com', 'street': "Calle 1",
            'activity_id': self.env['economic.activity'].search([], limit=1).id, 'district_id': district.id,
            'county_id': district.county_id.id, 'state_id': district.county_id.state_id.id,
        })
        order = self.env['sale.order'].create({
            'partner_id': customer.id, 'fiscal_position_id': position.id,
            'order_line': [Command.create({'product_id': self.product.id})],
        })
        self.assertEqual(order.order_line.tax_ids, position.map_tax(self.iva) if position else self.iva)
        order.action_confirm()
        order.order_line.qty_delivered = 1
        invoice = order._create_invoices()
        invoice.write({'tipo_documento': document_type, 'sequence': number, 'invoice_date': '2026-11-27',
                       'number_electronic': f'506271126003101000001{number}1{"00000001"}'})
        if tariff_head:
            # An export names the tariff heading of each line; it is written on the invoice.
            invoice.invoice_line_ids.tariff_head = tariff_head
        signed = []

        def sign(cert, password, xml):
            signed.append(xml)
            return xml.encode()

        with patch.object(api_facturae, 'sign_xml', side_effect=sign), \
                patch.object(api_facturae, 'get_token_hacienda',
                             side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.generate_and_send_invoice()
        self.assertEqual(len(signed), 1, invoice.einvoice_error_detail)
        self.assertEqual(invoice.amount_total, 1000, "no VAT is charged")
        document = etree.fromstring(signed[0].encode())

        def value(name):
            return document.xpath('string(//*[local-name()="%s"])' % name)

        return document, value

    def test_the_xml_of_an_exempt_sale(self):
        document, value = self._xml_of_a_sale(self._position('Exempt'), self._customer(), 'FE', '00200001010000000021')
        # v4.4 asks for a tax node on every line: an exempt one says so with the rate code 10 and no amount.
        self.assertEqual(value('CodigoTarifaIVA'), '10')
        self.assertEqual(float(value('Monto')), 0)
        self.assertEqual(float(value('TotalMercanciasExentas')), 1000)
        self.assertEqual(float(value('TotalExento')), 1000)
        self.assertEqual(float(value('TotalComprobante')), 1000)

    def test_the_xml_of_an_export(self):
        customer = self._customer(country_id=self.env.ref('base.us').id, vat=False, identification_id=False)
        document, value = self._xml_of_a_sale(
            self._position('Export'), customer, 'FEE', '00200001090000000022', tariff_head=TARIFF)
        self.assertEqual(document.tag.split('}')[-1], 'FacturaElectronicaExportacion')
        self.assertEqual(value('PartidaArancelaria'), TARIFF)
        self.assertEqual(value('CodigoTarifaIVA'), '01')
        self.assertEqual(float(value('Tarifa')), 0)
        self.assertEqual(float(value('TotalComprobante')), 1000)

    def test_the_xml_of_an_exonerated_sale(self):
        customer = self._customer(
            percentage_exoneration=100, exoneration_cabys_codes=CABYS,
            type_exoneration=self.env.ref('cr_electronic_invoice.AutEx_8').id, exoneration_number='ZF-0001',
            exoneration_issuer=self.env['issuer.ex'].search([], limit=1).id, date_issue='2026-01-15',
            exoneration_article='20', exoneration_clause='1')
        document, value = self._xml_of_a_sale(
            self._position(EXONERATION_FISCAL_POSITION), customer, 'FE', '00200001010000000023')
        self.assertEqual(value('TipoDocumentoEX1'), '08')
        self.assertEqual(value('NumeroDocumento'), 'ZF-0001')
        self.assertEqual(float(value('MontoExoneracion')), 130)
        self.assertEqual(float(value('ImpuestoNeto')), 0)
