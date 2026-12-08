import base64
from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae
from ..models.account_move import EXONERATION_FISCAL_POSITION
from .test_reference_xsd import reference_schema

WINE = '2421200000100'  # CABYS: wine of fresh grapes
DELIVERY = '6803000000000'  # CABYS: local delivery services
LAPTOP = '4524100000100'  # CABYS of the test laptop (a test value)
KEY = '50627112600310112345600200001010000000008100000008'  # electronic key of the test invoice


@tagged('post_install', '-at_install')
class TestExoneration(TransactionCase):
    """A customer's authorization exonerates a percentage of the IVA, only on its CABYS codes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        cr = cls.env.ref('base.cr')
        company.account_fiscal_country_id = cr  # the taxes below are of this country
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
            'name': "Cliente exonerado de prueba", 'percentage_exoneration': 50,
            'exoneration_cabys_codes': f"{WINE}\n2421100000000",
        })
        cls.wine = cls.env['product.product'].create(
            {'name': "Vino de prueba", 'cabys_code': WINE, 'taxes_id': [Command.set(cls.iva.ids)]})
        cls.delivery = cls.env['product.product'].create(
            {'name': "Envío de prueba", 'cabys_code': DELIVERY, 'taxes_id': [Command.set(cls.iva.ids)]})
        cls.env['account.journal'].create({'name': "Ventas exoneración", 'type': 'sale', 'code': 'TEXO'})
        cls.costa_rica, cls.group = cr, group

    def _exonerated(self, cabys, customer=None):
        return self.iva._cr_exonerated_for(customer or self.customer, cabys, self.position)

    def test_the_authorized_codes_are_read_from_any_layout(self):
        self.customer.exoneration_cabys_codes = f"{WINE}, 2421-1000-00000;\n 421300000100 texto"
        self.assertEqual(self.customer._cr_exoneration_cabys(), {WINE, '2421100000000', '0421300000100'})

    def test_half_of_the_iva_on_an_authorized_line(self):
        tax = self._exonerated(WINE)
        self.assertEqual((tax.amount, tax.percentage_exoneration, tax.has_exoneration, tax.tax_root),
                         (6.5, 6.5, True, self.iva))
        self.assertIn(self.position, tax.fiscal_position_ids, "offered only with the exoneration position")
        self.assertEqual(self._exonerated(WINE), tax, "created once per percentage")

    def test_in_full(self):
        self.customer.percentage_exoneration = 100
        tax = self._exonerated(WINE)
        self.assertEqual((tax.amount, tax.percentage_exoneration), (0, 13))

    def test_a_line_outside_the_authorization_keeps_the_full_iva(self):
        self.assertEqual(self._exonerated(DELIVERY), self.iva)
        self.assertEqual(self._exonerated(WINE)._cr_exonerated_for(self.customer, DELIVERY, self.position), self.iva,
                         "an exonerated tax goes back to the full IVA")
        self.assertEqual(self._exonerated(''), self.iva, "a line without CABYS")

    def test_a_percentage_out_of_range_exonerates_nothing(self):
        self.customer.percentage_exoneration = 130
        self.assertEqual(self._exonerated(WINE), self.iva)

    def test_another_exoneration_position_also_offers_the_tax(self):
        tax = self._exonerated(WINE)
        other = self.env['account.fiscal.position'].create({'name': EXONERATION_FISCAL_POSITION})
        self.assertEqual(self.iva._cr_exoneration_tax(50, other), tax)
        self.assertIn(other, tax.fiscal_position_ids)

    def test_a_price_with_the_iva_included_drops_with_the_exoneration(self):
        included = self.env['account.tax'].create({
            'name': "IVA incluido de prueba", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01',
            'iva_tax_code': '08', 'price_include_override': 'tax_included', 'tax_group_id': self.group.id,
            'country_id': self.costa_rica.id,
        })
        self.wine.write({'lst_price': 113, 'taxes_id': [Command.set(included.ids)]})
        self.customer.percentage_exoneration = 100
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [Command.create({'product_id': self.wine.id})],
        })
        line = invoice.invoice_line_ids
        line._compute_tax_ids()
        line._compute_price_unit()
        self.assertEqual(line.tax_ids.amount, 0)
        self.assertAlmostEqual(line.price_unit, 100, 2, "the customer pays the price without the IVA")

    def test_no_authorized_code_exonerates_nothing(self):
        self.customer.exoneration_cabys_codes = False
        self.assertEqual(self._exonerated(WINE), self.iva)

    def test_other_taxes_are_kept(self):
        taxes = (self.iva | self.service)._cr_exonerated_for(self.customer, WINE, self.position)
        self.assertIn(self.service, taxes)
        self.assertEqual(len(taxes), 2)

    def test_an_invoice_line_follows_the_authorization(self):
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [Command.create({'product_id': self.wine.id}),
                                 Command.create({'product_id': self.delivery.id})],
        })
        wine, delivery = invoice.invoice_line_ids
        self.assertEqual(wine._get_computed_taxes().amount, 6.5)
        self.assertEqual(delivery._get_computed_taxes(), self.iva)

    def test_a_wrong_exoneration_is_reported_before_sending(self):
        full = self.iva._cr_exoneration_tax(100, self.position)
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [
                Command.create({'product_id': self.wine.id, 'name': "Vino", 'tax_ids': [Command.set(full.ids)]}),
                Command.create({'product_id': self.delivery.id, 'name': "Envío", 'tax_ids': [Command.set(full.ids)]}),
            ],
        })
        problems = invoice.with_context(lang='en_US')._cr_exoneration_problems()
        self.assertEqual(len(problems), 2)
        self.assertIn("50%", problems[0], "the customer's percentage changed: update the taxes")
        self.assertIn(DELIVERY, problems[1], "a CABYS the authorization does not cover")
        invoice.invoice_line_ids[0].tax_ids = self.iva
        invoice.invoice_line_ids[1].tax_ids = self.iva
        problems = invoice.with_context(lang='en_US')._cr_exoneration_problems()
        self.assertEqual(len(problems), 1)
        self.assertIn("full IVA", problems[0], "an authorized line left with the full IVA (copied from an order)")
        invoice.invoice_line_ids[0].tax_ids = self._exonerated(WINE)
        self.assertEqual(invoice._cr_exoneration_problems(), [])
        invoice.invoice_line_ids[1].write({'price_unit': 0, 'tax_ids': self._exonerated(WINE).ids})
        self.assertEqual(invoice._cr_exoneration_problems(), [],
                         "a free line is not sent: nothing is asked of its CABYS")
        invoice.invoice_line_ids[1].write({'price_unit': 1000, 'tax_ids': self.iva.ids})
        self.customer.percentage_exoneration = 130
        self.assertEqual(len(invoice._cr_exoneration_problems()), 1, "said once, not once per line")

    def _refund(self, lines, reversed_entry=None):
        return self.env['account.move'].new({
            'move_type': 'out_refund', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'reversed_entry_id': reversed_entry,
            'invoice_line_ids': [Command.create({'product_id': product.id, 'name': product.name,
                                                 'tax_ids': [Command.set(taxes.ids)]}) for product, taxes in lines],
        })

    def test_a_credit_note_keeps_the_exoneration_of_its_invoice(self):
        """The authorization changed after the invoice (50 % then, 100 % now): the credit note keeps the invoice's."""
        half = self._exonerated(WINE)
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [Command.create({'product_id': self.wine.id, 'tax_ids': [Command.set(half.ids)]})],
        })
        self.customer.percentage_exoneration = 100
        self.assertEqual(self._refund([(self.wine, half)], invoice)._cr_exoneration_problems(), [])
        full = self.iva._cr_exoneration_tax(100, self.position)
        problems = self._refund([(self.wine, full)], invoice).with_context(lang='en_US')._cr_exoneration_problems()
        self.assertEqual(len(problems), 1)
        self.assertIn("the invoice it reverses", problems[0])
        self.assertTrue(self._refund([(self.delivery, half)], invoice)._cr_exoneration_problems(),
                        "a CABYS the invoice did not exonerate")
        for taxes, why in ((self.iva, "the full IVA"), (self.env['account.tax'], "no IVA"),
                           (half | self.iva, "the full IVA on top of the exoneration")):
            problems = self._refund([(self.wine, taxes)], invoice).with_context(lang='en_US')._cr_exoneration_problems()
            self.assertEqual(len(problems), 1, f"{why} where the invoice exonerated it")
            self.assertIn("must use the same tax", problems[0])

    def test_a_promotion_line_has_no_cabys_to_authorize(self):
        """A reward carries the taxes of the lines it discounts and no CABYS: the invoice and its credit note post."""
        half = self._exonerated(WINE)
        promo = self.env['product.product'].create({'name': "Promoción de prueba", 'type': 'service'})
        lines = [Command.create({'product_id': self.wine.id, 'price_unit': 1000, 'tax_ids': [Command.set(half.ids)]}),
                 Command.create({'product_id': promo.id, 'price_unit': -100, 'tax_ids': [Command.set(half.ids)]})]
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': lines})
        self.assertEqual(invoice._cr_exoneration_problems(), [])
        refund = self.env['account.move'].new({
            'move_type': 'out_refund', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'reversed_entry_id': invoice, 'invoice_line_ids': lines})
        self.assertEqual(refund._cr_exoneration_problems(), [])

    def test_a_discount_without_lines_of_its_taxes_is_said_before_posting(self):
        promo = self.env['product.product'].create({'name': "Promoción de prueba", 'type': 'service'})
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [
                Command.create({'product_id': self.wine.id, 'price_unit': 1000,
                                'tax_ids': [Command.set(self._exonerated(WINE).ids)]}),
                Command.create({'product_id': promo.id, 'price_unit': -100, 'tax_ids': [Command.set(self.iva.ids)]})]})
        self.assertEqual(len(invoice._cr_exoneration_problems()), 1)

    def test_updating_the_taxes_keeps_the_discount_with_its_lines(self):
        """An order copies the full IVA on the lines and on the reward; computing them again exonerates both."""
        promo = self.env['product.product'].create(
            {'name': "Promoción de prueba", 'type': 'service', 'taxes_id': [Command.set(self.iva.ids)]})
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [
                Command.create({'product_id': self.wine.id, 'price_unit': 1000,
                                'tax_ids': [Command.set(self.iva.ids)]}),
                Command.create({'product_id': promo.id, 'price_unit': -100, 'tax_ids': [Command.set(self.iva.ids)]})]})
        invoice.invoice_line_ids._compute_tax_ids()
        wine, reward = invoice.invoice_line_ids
        self.assertTrue(wine.tax_ids.has_exoneration)
        self.assertEqual(reward.tax_ids, wine.tax_ids)

    def test_updating_the_taxes_keeps_the_iva_of_a_discount_whose_product_has_none(self):
        promo = self.env['product.product'].create(
            {'name': "Promoción sin impuestos de prueba", 'type': 'service', 'taxes_id': [Command.clear()]})
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [
                Command.create({'product_id': self.wine.id, 'price_unit': 1000,
                                'tax_ids': [Command.set(self.iva.ids)]}),
                Command.create({'product_id': promo.id, 'price_unit': -100, 'tax_ids': [Command.set(self.iva.ids)]})]})
        invoice.invoice_line_ids._compute_tax_ids()
        wine, reward = invoice.invoice_line_ids
        self.assertTrue(reward.tax_ids)
        self.assertEqual(reward.tax_ids, wine.tax_ids)

    def test_a_final_invoice_with_a_down_payment_and_its_credit_note_are_posted(self):
        half = self._exonerated(WINE)
        advance = self.env['product.product'].create({'name': "Anticipo de prueba", 'type': 'service'})
        lines = [
            Command.create({'product_id': self.wine.id, 'price_unit': 1000, 'tax_ids': [Command.set(half.ids)]}),
            Command.create({'product_id': advance.id, 'price_unit': 300, 'quantity': -1, 'is_downpayment': True,
                            'tax_ids': [Command.set(half.ids)]})]
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': lines})
        self.assertEqual(invoice._cr_exoneration_problems(), [])
        refund = self.env['account.move'].new({
            'move_type': 'out_refund', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'reversed_entry_id': invoice, 'invoice_line_ids': lines})
        self.assertEqual(refund._cr_exoneration_problems(), [])
        # the down payment does not hide a discount that cannot be sent
        promo = self.env['product.product'].create({'name': "Promoción de prueba", 'type': 'service'})
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [*lines, Command.create({
                'product_id': promo.id, 'price_unit': -5000, 'tax_ids': [Command.set(half.ids)]})]})
        self.assertEqual(len(invoice._cr_exoneration_problems()), 1)

    def test_a_credit_note_of_its_own_follows_the_current_authorization(self):
        problems = self._refund([(self.delivery, self._exonerated(WINE))]).with_context(
            lang='en_US')._cr_exoneration_problems()
        self.assertEqual(len(problems), 1)
        self.assertIn(DELIVERY, problems[0], "a CABYS the authorization does not cover")

    def _free_trade_zone(self, **vals):
        """A Free Trade Zone company (authorization type 08) whose activity needs the products of LAPTOP only."""
        return self.env['res.partner'].create({
            'name': "Empresa de zona franca de prueba", 'percentage_exoneration': 100,
            'type_exoneration': self.env.ref('cr_electronic_invoice.AutEx_8').id, 'exoneration_number': 'ZF-0001',
            'exoneration_issuer': self.env['issuer.ex'].search([], limit=1).id, 'date_issue': '2026-01-15',
            'exoneration_cabys_codes': LAPTOP, 'exoneration_article': '20', 'exoneration_clause': '1', **vals})

    def test_a_free_trade_zone_exoneration_needs_no_expiration_date(self):
        free_zone = self._free_trade_zone()
        self.assertTrue(free_zone.exoneration_free_trade_zone)
        invoice = self.env['account.move'].new({'move_type': 'out_invoice', 'partner_id': free_zone.id})
        self.assertEqual(invoice._cr_exoneration_missing_fields(), [])
        invoice.partner_id = self._free_trade_zone(exoneration_cabys_codes=False)
        self.assertEqual(invoice.with_context(lang='en_US')._cr_exoneration_missing_fields(),
                         ["Authorized CABYS Codes"], "it covers only the goods and services of its activity")

    def test_a_free_trade_zone_exoneration_covers_only_its_activity(self):
        """A company that needs laptops for its activity: the laptop is exonerated, a wine keeps the full IVA."""
        free_zone = self._free_trade_zone()
        self.assertEqual(self._exonerated(LAPTOP, free_zone).amount, 0)
        self.assertEqual(self._exonerated(WINE, free_zone), self.iva)

    def test_a_free_trade_zone_exoneration_is_always_100(self):
        laptop = self.env['product.product'].create(
            {'name': "Portátil de prueba", 'cabys_code': LAPTOP, 'taxes_id': [Command.set(self.iva.ids)]})
        free_zone = self._free_trade_zone()
        invoice = self.env['account.move'].new({
            'move_type': 'out_invoice', 'partner_id': free_zone.id, 'fiscal_position_id': self.position.id,
            'invoice_line_ids': [Command.create({'product_id': laptop.id, 'name': "Portátil",
                                                 'tax_ids': [Command.set(self._exonerated(LAPTOP, free_zone).ids)]})],
        })
        self.assertEqual(invoice._cr_exoneration_problems(), [])
        free_zone.percentage_exoneration = 50
        problems = invoice.with_context(lang='en_US')._cr_exoneration_problems()
        self.assertEqual(len(problems), 1)
        self.assertIn("always 100", problems[0])

    def test_the_xml_of_a_free_trade_zone_invoice(self):
        """The document Hacienda gets: the authorized line carries the type 08 exoneration (its issue date, the whole
        13 % and its amount) and no expiration date; a line outside the authorization carries the full IVA."""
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
                                'tax_ids': [Command.set(self._exonerated(LAPTOP, free_zone).ids)]}),
                Command.create({'product_id': self.wine.id, 'name': "Vino", 'price_unit': 100,
                                'tax_ids': [Command.set(self._exonerated(WINE, free_zone).ids)]}),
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
        self.assertFalse(document.xpath('//*[contains(local-name(), "Vencimiento")]'), "a type 08 has no expiration")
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
        self.assertFalse(wine_line.xpath('.//*[local-name()="Exoneracion"]'), "the wine is not in its activity")
        self.assertEqual(float(value(wine_line, 'Tarifa')), 13)
        self.assertEqual(float(value(wine_line, 'ImpuestoNeto')), 13, "the full IVA")

    def test_other_authorizations_still_need_an_expiration_date(self):
        self.customer.write({
            'type_exoneration': self.env.ref('cr_electronic_invoice.AutEx_1').id, 'exoneration_number': 'AL-0001',
            'exoneration_issuer': self.env['issuer.ex'].search([], limit=1).id, 'date_issue': '2026-01-15'})
        self.assertFalse(self.customer.exoneration_free_trade_zone)
        invoice = self.env['account.move'].new({'move_type': 'out_invoice', 'partner_id': self.customer.id})
        self.assertEqual(invoice.with_context(lang='en_US')._cr_exoneration_missing_fields(), ["Expiration Date"],
                         "a type 01 cites no article or clause")

    def test_types_02_03_and_08_need_the_article_and_clause_of_the_law(self):
        """The XML cites them for these types: without them the document cannot be built."""
        # A clean database has no Spanish terms of this module yet: activating the language does not load them.
        self.env['res.lang']._activate_lang('es_CR')
        self.env['ir.module.module'].search([('name', '=', 'cr_electronic_invoice')])._update_translations(
            'es_CR', overwrite=True)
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

    def _summary_of(self, partner, lines, number, document='FE', vendor_ref=True, rejected=False):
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
            # the FEC refers to the supplier's own document, so it needs the number of it
            'ref': f'PROV-{number}' if document == 'FEC' and vendor_ref else False,
            # a document Hacienda already rejected, with the XML it was sent with
            **({'state_tributacion': 'rechazado', 'xml_comprobante': base64.b64encode(b'<old/>')} if rejected else {}),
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
        if not vendor_ref:
            # the document is refused before it is signed: the caller reads the error left on the invoice
            self.refused_invoice = invoice
            return None
        self.assertEqual(len(signed), 1, repr(invoice.einvoice_error_detail))
        self.signed_xml = signed[0]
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
        exonerated = self._exonerated(LAPTOP, free_zone)
        mixed = self._summary_of(free_zone, [(laptop, 1000, exonerated), (self.delivery, 500, self.iva)], 1)
        self.assertEqual(mixed, ([('01', '08', 65.0)], 65.0), "only the delivery charges IVA")
        self.assertEqual(self._summary_of(free_zone, [(laptop, 1000, exonerated)], 2), ([], 0.0),
                         "a document exonerated in full charges no tax: no breakdown, as Hacienda accepts it")
        self.customer.write({
            'type_exoneration': self.env.ref('cr_electronic_invoice.AutEx_1').id, 'exoneration_number': 'AL-0001',
            'exoneration_issuer': self.env['issuer.ex'].search([], limit=1).id, 'date_issue': '2026-01-15',
            'date_expiration': '2027-01-15'})
        half = self._summary_of(self.customer, [(self.wine, 1000, self._exonerated(WINE))], 3)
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
        full, half = self._exonerated(LAPTOP, free_zone), self._exonerated(WINE)
        self.assertEqual(self._summary_of(supplier, [(laptop, 1000, full), (self.delivery, 500, self.iva)], 4,
                                          'FEC'), ([('01', '08', 65.0)], 65.0), "mixed")
        self.assertEqual(self._summary_of(supplier, [(self.wine, 1000, half)], 5, 'FEC'),
                         ([('01', '08', 65.0)], 65.0), "partial")
        self.assertEqual(self._summary_of(supplier, [(laptop, 1000, full)], 6, 'FEC'), ([], 0.0), "complete")

    def test_an_fec_carries_the_reference_the_schema_requires(self):
        """EINV-15: the v4.4 schema of the FEC requires <InformacionReferencia> (Hacienda rejected the FEC without it).
        With no reference chosen by the user, the FEC refers to the supplier's document: type 99 described in
        TipoDocRefOTRO, code 04, the invoice date and the number of the supplier's bill (Hacienda needs <Numero>)."""
        supplier = self.env['res.partner'].create({'name': "Proveedor de prueba"})
        self._summary_of(supplier, [(self.wine, 1000, self.iva)], 8, 'FEC')
        references = etree.fromstring(self.signed_xml.encode()).xpath('//*[local-name()="InformacionReferencia"]')
        self.assertEqual(len(references), 1, "exactly one reference, before the signature")
        reference = references[0]
        self.assertEqual([etree.QName(node).localname for node in reference],
                         ['TipoDocIR', 'TipoDocRefOTRO', 'Numero', 'FechaEmisionIR', 'Codigo', 'Razon'])
        self.assertEqual(reference.xpath('string(*[local-name()="TipoDocIR"])'), '99')
        self.assertEqual(reference.xpath('string(*[local-name()="TipoDocRefOTRO"])'), 'Documento del proveedor')
        self.assertEqual(reference.xpath('string(*[local-name()="Numero"])'), 'PROV-8')
        self.assertEqual(reference.xpath('string(*[local-name()="Codigo"])'), '04')
        self.assertEqual(reference.xpath('string(*[local-name()="FechaEmisionIR"])'), '2026-11-27T12:00:00-06:00')
        schema, namespace = reference_schema('FacturaElectronicaCompra_V4.4.xsd')
        self.assertEqual(etree.QName(reference).namespace, namespace)
        self.assertTrue(schema.validate(reference), schema.error_log.last_error)

    def test_an_fec_without_the_supplier_number_is_not_issued(self):
        """Hacienda pruebas rejected it (-131, -80): the user is told to fill the bill reference instead."""
        supplier = self.env['res.partner'].create({'name': "Proveedor sin referencia"})
        self._summary_of(supplier, [(self.wine, 1000, self.iva)], 9, 'FEC', vendor_ref=False)
        invoice = self.refused_invoice
        self.assertIn('Bill Reference', invoice.einvoice_error_detail)
        self.assertNotEqual(invoice.state_tributacion, 'aceptado')

    def test_a_rejected_fec_without_the_supplier_number_keeps_its_key(self):
        """The number is checked before the rejected FEC takes a new sequence: the retry finds the same key and XML."""
        supplier = self.env['res.partner'].create({'name': "Proveedor rechazado sin referencia"})
        number_before = f'5062711260031011234560020000101000000000{10}100000008'
        self._summary_of(supplier, [(self.wine, 1000, self.iva)], 10, 'FEC', vendor_ref=False, rejected=True)
        invoice = self.refused_invoice
        self.assertIn('Bill Reference', invoice.einvoice_error_detail)
        self.assertEqual(invoice.number_electronic, number_before)
        self.assertEqual(invoice.sequence, f'0020000101000000000{10}')
        self.assertEqual(base64.b64decode(invoice.xml_comprobante), b'<old/>')

    def test_the_tax_breakdown_of_an_export_keeps_the_zero_rate(self):
        """An FEE carries no exoneration; a code at 0 % because of its rate keeps its breakdown, as it always did."""
        zero = self.iva.copy({'name': "IVA 0 % de prueba", 'amount': 0, 'iva_tax_code': '01'})
        customer = self.env['res.partner'].create({'name': "Cliente del exterior de prueba"})
        mixed = self._summary_of(customer, [(self.delivery, 500, zero), (self.wine, 1000, self.iva)], 7, 'FEE')
        self.assertEqual(mixed, ([('01', '01', 0.0), ('01', '08', 130.0)], 130.0))
        self.assertEqual(self._summary_of(customer, [(self.delivery, 500, zero)], 8, 'FEE'),
                         ([('01', '01', 0.0)], 0.0), "an export at 0 % still carries its breakdown")
