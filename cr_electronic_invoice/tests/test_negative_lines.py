from itertools import count
from unittest.mock import MagicMock, patch

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae

CABYS = '2421200000100'
SEQUENCE = count(1)


@tagged('post_install', '-at_install')
class TestNegativeLines(TransactionCase):
    """Hacienda takes no negative line: a promotion goes as a commercial discount of the lines with the same
    taxes, and the document adds up to the invoice."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cr = cls.env.ref('base.cr')
        company = cls.env.company
        # the amounts of these tests are in colones, whatever the currency of the database is
        cls.crc = cls.env.ref('base.CRC')
        cls.crc.active = True
        if company.currency_id != cls.crc:  # an invoice in another currency is only posted with an exchange rate
            cls.env['res.currency.rate'].create(
                {'currency_id': cls.crc.id, 'company_id': company.id, 'name': '2026-01-01', 'rate': 500})
        group = cls.env['account.tax.group'].create(
            {'name': "IVA de prueba", 'company_id': company.id, 'country_id': cr.id})
        values = {'type_tax_use': 'sale', 'tax_code': '01', 'tax_group_id': group.id, 'company_id': company.id,
                  'country_id': cr.id, 'price_include_override': 'tax_included'}
        cls.iva13 = cls.env['account.tax'].create(
            {'name': "IVA 13 de prueba", 'amount': 13, 'iva_tax_code': '08', **values})
        cls.iva1 = cls.env['account.tax'].create(
            {'name': "IVA 1 de prueba", 'amount': 1, 'iva_tax_code': '02', **values})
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
            'name': "Cliente de prueba", 'vat': '3101000099', 'email': 'cliente@example.com', 'street': "Calle 2",
            **address})
        cls.product = cls.env['product.product'].create({'name': "Producto de prueba", 'cabys_code': CABYS})
        # as a reward product: no CABYS of its own
        cls.promo = cls.env['product.product'].create({'name': "Promo de prueba", 'type': 'service'})

    def _line(self, price, quantity=1, taxes=None, product=None, **values):
        product = self.product if product is None else product
        taxes = self.iva13 if taxes is None else taxes
        return Command.create({'product_id': product.id, 'name': product.name, 'price_unit': price,
                               'quantity': quantity, 'tax_ids': [Command.set(taxes.ids)], **values})

    def _send(self, lines, document='FE', **values):
        """The invoice and the XML signed for it (None when it was not built); nothing reaches Hacienda."""
        consecutive = '002000010100000%05d' % next(SEQUENCE)
        invoice = self.env['account.move'].create({
            'move_type': 'out_refund' if document == 'NC' else 'out_invoice', 'partner_id': self.customer.id,
            'tipo_documento': document, 'invoice_date': '2026-11-28', 'currency_id': self.crc.id,
            'number_electronic': '506281126003101123456' + consecutive + '100000009',
            'sequence': consecutive, 'invoice_line_ids': lines, **values,
        })
        signed = []

        def sign(cert, password, xml):
            signed.append(xml)
            return xml.encode()

        with patch.object(api_facturae, 'sign_xml', side_effect=sign), \
                patch.object(api_facturae, 'get_token_hacienda',
                             side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.generate_and_send_invoice()
        return invoice, etree.fromstring(signed[0].encode()) if signed else None

    @staticmethod
    def _nodes(node, name):
        return node.xpath('.//*[local-name()="%s"]' % name)

    def _number(self, node, name):
        return float(self._nodes(node, name)[0].text)

    def _discounts(self, line):
        return [(self._nodes(d, 'CodigoDescuento')[0].text, self._number(d, 'MontoDescuento'))
                for d in self._nodes(line, 'Descuento')]

    def _assert_adds_up(self, invoice, xml):
        summary = self._nodes(xml, 'ResumenFactura')[0]
        lines = self._nodes(xml, 'LineaDetalle')
        self.assertAlmostEqual(self._number(summary, 'TotalComprobante'), invoice.amount_total, delta=0.01)
        self.assertAlmostEqual(self._number(summary, 'TotalImpuesto'), invoice.amount_tax, delta=0.01)
        self.assertAlmostEqual(self._number(summary, 'TotalVentaNeta'), invoice.amount_untaxed, delta=0.01)
        self.assertAlmostEqual(self._number(summary, 'TotalVenta') - self._number(summary, 'TotalDescuentos'),
                               self._number(summary, 'TotalVentaNeta'), places=5)
        self.assertAlmostEqual(sum(amount for line in lines for _code, amount in self._discounts(line)),
                               self._number(summary, 'TotalDescuentos'), places=4)
        for line in lines:
            self.assertAlmostEqual(
                self._number(line, 'MontoTotal') - sum(amount for _code, amount in self._discounts(line)),
                self._number(line, 'SubTotal'), places=5)
        self.assertFalse([node.text for node in xml.iter() if (node.text or '').strip().startswith('-')
                          and node.text.strip()[1:].replace('.', '').isdigit()], "no negative amount")

    def test_a_promotion_is_a_discount_on_the_ticket_the_invoice_and_the_credit_note(self):
        for document in ('TE', 'FE', 'NC'):
            invoice, xml = self._send([self._line(28500), self._line(14250, 2), self._line(-5700, product=self.promo)],
                                      document)
            self.assertIsNotNone(xml, invoice.einvoice_error_detail)
            self.assertEqual(invoice.amount_total, 51300)
            lines = self._nodes(xml, 'LineaDetalle')
            self.assertEqual(len(lines), 2)
            self.assertEqual([[code for code, _amount in self._discounts(line)] for line in lines], [['07'], ['07']])
            self._assert_adds_up(invoice, xml)

    def test_the_alert_shows_the_amount_with_its_currency(self):
        invoice, _xml = self._send([self._line(64800.00002)])
        text = invoice._cr_einvoice_alert_texts()['customer']
        self.assertNotIn('.00002', text)
        self.assertIn(invoice.currency_id.symbol, text)

    def test_the_promotion_stays_within_its_tax(self):
        invoice, xml = self._send([
            self._line(11300), self._line(10100, taxes=self.iva1),
            self._line(-1010, taxes=self.iva1, product=self.promo)])
        self.assertIsNotNone(xml, invoice.einvoice_error_detail)
        first, second = self._nodes(xml, 'LineaDetalle')
        self.assertFalse(self._discounts(first))
        self.assertEqual(self._discounts(second), [('07', 1000.0)])
        self._assert_adds_up(invoice, xml)

    def test_a_line_keeps_its_own_discount(self):
        other = self.env['discount.code'].search([('code', '=', '05')], limit=1)
        invoice, xml = self._send([
            self._line(11300, discount=10), self._line(11300, discount=10, discount_code_id=other.id),
            self._line(-2260, product=self.promo)])
        self.assertIsNotNone(xml, invoice.einvoice_error_detail)
        first, second = self._nodes(xml, 'LineaDetalle')
        self.assertEqual(self._discounts(first), [('07', 2000.0)])
        self.assertEqual(self._discounts(second), [('05', 1000.0), ('07', 1000.0)])
        self._assert_adds_up(invoice, xml)

    def test_a_line_given_away_is_a_commercial_discount(self):
        invoice, xml = self._send([self._line(11300), self._line(11300, discount=100)])
        self.assertIsNotNone(xml, invoice.einvoice_error_detail)
        _paid, gift = self._nodes(xml, 'LineaDetalle')
        self.assertEqual(self._discounts(gift), [('07', 10000.0)])
        self._assert_adds_up(invoice, xml)

    def test_combos_send_their_items_and_not_the_combo(self):
        """Sales and the point of sale invoice the combo itself as a section: only its items, at their share of the
        combo price, are lines of the document."""
        section = Command.create({'display_type': 'line_section', 'name': "Combo de prueba x 1"})
        invoice, xml = self._send(
            [section, self._line(6000), self._line(4000), section, self._line(6000), self._line(4000)], 'TE')
        self.assertIsNotNone(xml, invoice.einvoice_error_detail)
        self.assertEqual([self._number(line, 'NumeroLinea') for line in self._nodes(xml, 'LineaDetalle')],
                         [1, 2, 3, 4])
        self._assert_adds_up(invoice, xml)

    def test_a_full_promotion_on_many_units(self):
        """The price without taxes is rounded per unit (1769.91 x 100), a few cents short of the promotion."""
        invoice, xml = self._send([self._line(2000, 100), self._line(-200000, product=self.promo)], 'TE')
        self.assertIsNotNone(xml, invoice.einvoice_error_detail)
        self.assertAlmostEqual(self._number(self._nodes(xml, 'ResumenFactura')[0], 'TotalComprobante'), 0, delta=0.01)

    def _assert_not_sent(self, lines, text):
        invoice, xml = self._send(lines)
        self.assertIsNone(xml)
        self.assertEqual(invoice.state_tributacion, 'error')
        self.assertIn(text, invoice.einvoice_error_detail)

    def test_what_cannot_be_a_discount_is_not_sent(self):
        self._assert_not_sent([self._line(11300), self._line(-1000, taxes=self.iva1, product=self.promo)],
                              "only add up to 0")
        self._assert_not_sent([self._line(1130), self._line(-2260, product=self.promo)], "only add up to 1000")
        self._assert_not_sent([self._line(11300), self._line(1130, -1)], "negative quantity")
        self._assert_not_sent([self._line(11300), self._line(-1130, -1)], "negative quantity")
        self._assert_not_sent([self._line(11300), self._line(-1130, is_downpayment=True)], "down payment")
        with patch.object(type(self.env['account.move']), '_cr_einvoice_payment_products',
                          lambda move: self.promo):
            self._assert_not_sent([self._line(11300), self._line(-1130, product=self.promo)], "gift card")

    def test_a_promotion_of_everything_leaves_exact_zeros(self):
        invoice, xml = self._send([self._line(1000, quantity=3), self._line(1000, quantity=3),
                                   self._line(-6000, product=self.promo)])
        self.assertTrue(xml is not None, invoice.message_ids.mapped('body'))
        self.assertEqual([float(node.text) for node in self._nodes(xml, 'SubTotal')], [0.0, 0.0])
        text = etree.tostring(xml).decode()
        self.assertNotIn('e-0', text)
        self.assertNotIn('>-0', text)

    def test_a_negative_line_discounted_in_full_is_not_sent(self):
        invoice, xml = self._send([self._line(1000), self._line(-100, product=self.promo, discount=100)])
        self.assertTrue(xml is not None, invoice.message_ids.mapped('body'))
        self.assertEqual(len(self._nodes(xml, 'LineaDetalle')), 1)
        self.assertNotIn('>-', etree.tostring(xml).decode())
        self.assertAlmostEqual(float(self._nodes(xml, 'TotalComprobante')[0].text), invoice.amount_total, delta=0.01)

    # A line at no price: Hacienda rejects it (-150), with or without CABYS. It is left out of the document, also when
    # a stuck or rejected document is sent again.

    def _free(self, **values):
        # the free shipping or pick-up of a web order: a service of its own, with no CABYS
        return self._line(0, product=self.promo, **values)

    def _signing(self):
        signed = []

        def sign(cert, password, xml):
            signed.append(xml)
            return xml.encode()

        return signed, patch.object(api_facturae, 'sign_xml', side_effect=sign), patch.object(
            api_facturae, 'get_token_hacienda', side_effect=api_facturae.HaciendaUnavailable('not sent in a test'))

    def _check_only_the_paid_line(self, invoice, xml):
        lines = self._nodes(xml, 'LineaDetalle')
        self.assertEqual([self._nodes(line, 'NumeroLinea')[0].text for line in lines], ['1'])
        self.assertAlmostEqual(float(self._nodes(xml, 'TotalComprobante')[0].text), invoice.amount_total, delta=0.01)

    def test_a_free_line_is_not_sent(self):
        invoice, xml = self._send([self._free(), self._line(1000), self._free(quantity=-1)])
        self.assertTrue(xml is not None, invoice.einvoice_error_detail)
        self._check_only_the_paid_line(invoice, xml)

    def test_a_document_with_nothing_to_charge_says_why_it_is_not_sent(self):
        self.env = self.env(context=dict(self.env.context, lang='en_US'))  # the reason is kept as it was written
        invoice, xml = self._send([self._free()])
        self.assertIsNone(xml)
        self.assertEqual(invoice.state_tributacion, 'error')
        self.assertIn('detail', invoice.einvoice_error_detail.lower())

    def test_retry_sends_a_stuck_document_without_the_free_line(self):
        invoice, __ = self._send([self._line(1000), self._free()])
        # as the one left in error by the missing CABYS of its free line: no XML was built
        invoice.write({'xml_comprobante': False, 'state_tributacion': 'error'})
        signed, sign, token = self._signing()
        with sign, token:
            invoice.action_cr_einvoice_retry()
        self.assertEqual(len(signed), 1, invoice.einvoice_error_detail)
        self._check_only_the_paid_line(invoice, etree.fromstring(signed[0].encode()))

    def test_the_replacement_of_a_rejected_document_has_no_free_line(self):
        self.env.company.phone = '+506 2222 2222'  # read to build the new key
        invoice, __ = self._send([self._line(1000), self._free()])
        invoice.journal_id.FE_sequence_id = self.env['ir.sequence'].create(
            {'name': "FE de prueba", 'padding': 10, 'company_id': invoice.company_id.id})
        invoice.state_tributacion = 'rechazado'
        old_key = invoice.number_electronic
        signed, sign, token = self._signing()
        with sign, token:
            invoice.action_cr_einvoice_replace()
        self.assertEqual(len(signed), 1, invoice.einvoice_error_detail)
        self.assertNotEqual(invoice.number_electronic, old_key)
        xml = etree.fromstring(signed[0].encode())
        self._check_only_the_paid_line(invoice, xml)
        reference = self._nodes(xml, 'InformacionReferencia')[0]
        self.assertEqual([self._nodes(reference, tag)[0].text for tag in ('TipoDocIR', 'Numero', 'Codigo')],
                         ['10', old_key, '16'])

    def test_a_line_without_vat_goes_as_exempt(self):
        """The 4.4 schema requires a tax on every line: one without it carries the exempt rate (10)."""
        invoice, xml = self._send([self._line(1000), self._line(500, taxes=self.env['account.tax'])])
        self.assertTrue(xml is not None, invoice.einvoice_error_detail)
        lines = self._nodes(xml, 'LineaDetalle')
        self.assertEqual([self._nodes(line, 'CodigoTarifaIVA')[0].text for line in lines], ['08', '10'])
        self.assertAlmostEqual(float(self._nodes(xml, 'TotalComprobante')[0].text), invoice.amount_total, delta=0.01)

    def test_a_credit_note_with_a_line_without_cabys_is_not_sent(self):
        plain = self.env['product.product'].create({'name': "Sin CABYS de prueba"})
        note, xml = self._send([self._line(1000), self._line(500, product=plain)], document='NC')
        self.assertTrue(xml is None)
        self.assertIn("CABYS", note.einvoice_error_detail)

    def test_a_key_that_could_not_be_read_leaves_the_documents_in_the_queue(self):
        invoice, __ = self._send([self._line(1000)])
        invoice.action_post()
        self.env.invalidate_all()
        invoice.write({'xml_comprobante': False, 'state_tributacion': False})
        invoice.company_id.date_expiration_sign = False
        invoice.company_id.einvoice_issue_email = 'facturacion@example.com'
        Mail = self.env['mail.mail'].sudo()
        before = Mail.search_count([('email_to', '=', 'facturacion@example.com')])
        self.env['account.move']._send_invoices_to_hacienda(max_invoices=1000)
        self.env['account.move']._send_invoices_to_hacienda(max_invoices=1000)
        self.assertFalse(invoice.state_tributacion)
        self.assertTrue(invoice.einvoice_error_detail)
        self.assertEqual(Mail.search_count([('email_to', '=', 'facturacion@example.com')]), before + 1, "told once")

    def _biller(self):
        return self.env['res.users'].create({
            'name': "Facturación de prueba", 'login': 'facturacion.prueba@example.com',
            'group_ids': [Command.set([self.env.ref('base.group_user').id,
                                       self.env.ref('account.group_account_invoice').id])]})

    def test_who_is_not_an_administrator_sends_retries_and_replaces(self):
        self.env.company.phone = '+506 2222 2222'
        invoice, __ = self._send([self._line(1000)])
        invoice.journal_id.FE_sequence_id = self.env['ir.sequence'].create(
            {'name': "FE de prueba", 'padding': 10, 'company_id': invoice.company_id.id})
        user = self._biller()
        for state, action in ((False, 'generate_and_send_invoice'), ('error', 'action_cr_einvoice_retry'),
                              ('rechazado', 'action_cr_einvoice_replace')):
            self.env.invalidate_all()  # the XML is saved as an attachment, behind the field's cache
            invoice.write({'xml_comprobante': False, 'state_tributacion': state})
            self.env.invalidate_all()
            signed, sign, token = self._signing()
            with sign, token:
                getattr(invoice.with_user(user), action)()
            self.assertEqual(len(signed), 1, f"{action}: {invoice.einvoice_error_detail}")

    def test_who_is_not_an_administrator_logs_in_to_hacienda(self):
        self.env.company.write({'frm_ws_identificador': 'cpj-prueba', 'frm_ws_password': 'clave de prueba'})
        invoice, __ = self._send([self._line(1000)])
        answer = MagicMock(status_code=200)
        answer.json.return_value = {'access_token': 'token-de-prueba', 'expires_in': 0}
        with patch.object(api_facturae.requests, 'request', return_value=answer) as request:
            token = api_facturae.get_token_hacienda(invoice.with_user(self._biller()), 'api-stag')
        self.assertEqual(token, 'token-de-prueba')
        self.assertEqual(request.call_args.kwargs['data']['password'], 'clave de prueba')

    def test_who_is_not_an_administrator_signs_the_receipt_of_a_payment(self):
        self.env.company.phone = '+506 2222 2222'  # part of the receipt's key
        invoice, __ = self._send([self._line(1000)])
        invoice.action_post()
        invoice.sudo().rep_string = ('<Rep><Clave></Clave><NumeroConsecutivo></NumeroConsecutivo>'
                                     '<FechaEmision></FechaEmision></Rep>')
        user = self._biller()
        with self.assertRaises(AccessError):
            invoice.with_user(user).write({'rep_string': "<Otro/>"})
        self.env.invalidate_all()
        signed, sign, __ = self._signing()
        wizard = self.env['account.payment.register'].with_user(user).with_context(
            active_model='account.move', active_ids=invoice.ids).create({})
        with sign, patch.object(api_facturae, 'get_token_hacienda', return_value='token-de-prueba'), \
                patch.object(api_facturae, 'send_xml_rep'), \
                patch.object(api_facturae, 'consulta_clave', return_value={'ind-estado': 'procesando'}):
            payment = wizard._create_payments()
        self.assertEqual(len(signed), 1)
        self.assertIn(payment.clave, signed[0])

    def test_who_does_not_invoice_neither_signs_nor_reaches_hacienda(self):
        self.env.company.write({'frm_ws_identificador': 'cpj-prueba', 'frm_ws_password': 'clave de prueba'})
        invoice, __ = self._send([self._line(1000)])
        groups = [('base.group_user',), ('base.group_portal',)]
        if self.env.ref('purchase.group_purchase_user', raise_if_not_found=False):
            groups.append(('base.group_user', 'purchase.group_purchase_user'))
        for number, xmlids in enumerate(groups):
            user = self.env['res.users'].create({
                'name': "Sin facturación de prueba", 'login': 'sin.facturacion%s@example.com' % number,
                'group_ids': [Command.set([self.env.ref(xmlid).id for xmlid in xmlids])]})
            # the recordset of the caller's own call, as an RPC would have it
            theirs = invoice.with_user(user)
            signed, sign, __ = self._signing()
            with sign, patch.object(api_facturae.requests, 'request') as request:
                for name in ('generate_and_send_invoice', 'action_create_fec', 'send_mrs_to_hacienda',
                             'action_send_mrs_to_hacienda', 'action_check_hacienda', 'action_cr_einvoice_retry',
                             'action_cr_einvoice_replace'):
                    with self.assertRaises(AccessError, msg=name):
                        getattr(theirs, name)()
                with self.assertRaises(AccessError):
                    theirs.generate_and_send_invoices(theirs)
                with self.assertRaises(AccessError):
                    api_facturae.get_token_hacienda(theirs, 'api-stag')
                with self.assertRaises(AccessError):
                    self.env.company.with_user(user).test_get_token()
            self.assertFalse(signed)
            request.assert_not_called()

    def test_the_scheduled_sending_runs_as_the_system(self):
        invoice, __ = self._send([self._line(1000)])
        invoice.action_post()
        self.env.invalidate_all()
        invoice.write({'xml_comprobante': False, 'state_tributacion': False})
        self.env.invalidate_all()
        seller = self.env['res.users'].create({
            'name': "Vendedor de prueba", 'login': 'vendedor.prueba@example.com',
            'group_ids': [Command.set([self.env.ref('base.group_user').id])]})
        signed, sign, token = self._signing()
        # what the point of sale does for its seller: the same call with the system's rights
        with sign, token:
            invoice.with_user(seller).sudo().generate_and_send_invoice()
        self.assertEqual(len(signed), 1, invoice.einvoice_error_detail)

    def test_a_default_value_does_not_fill_the_receipt_text(self):
        self.env['ir.default'].set('account.move', 'rep_string', "<Otro/>")
        invoice, __ = self._send([self._line(1000)])
        draft = invoice.copy()
        self.assertFalse(draft.sudo().rep_string)

    def test_a_discount_keeps_the_code_of_its_line(self):
        """A volume discount is sent as 04 and a promotion as 06; each keeps its own block."""
        volume = self.env['discount.code'].search([('code', '=', '04')], limit=1)
        promotion = self.env['discount.code'].search([('code', '=', '06')], limit=1)
        invoice, xml = self._send([
            self._line(11300), self._line(5650),
            self._line(-1130, product=self.promo, discount_code_id=volume.id),
            self._line(-565, product=self.promo, discount_code_id=promotion.id)])
        blocks = [self._discounts(line) for line in self._nodes(xml, 'LineaDetalle')]
        self.assertEqual([[code for code, _amount in block] for block in blocks], [['04', '06'], ['04', '06']])
        totals = {code: sum(amount for block in blocks for c, amount in block if c == code) for code in ('04', '06')}
        self.assertAlmostEqual(totals['04'], 1000.0, places=2)
        self.assertAlmostEqual(totals['06'], 500.0, places=2)
        self._assert_adds_up(invoice, xml)

    def test_the_codes_a_negative_line_cannot_carry(self):
        """A bonus is sent as a commercial discount; 99 needs its text, which is sent escaped."""
        bonus = self.env['discount.code'].search([('code', '=', '03')], limit=1)
        discount = self._line(-1130, product=self.promo, discount_code_id=bonus.id)
        invoice, xml = self._send([self._line(11300), discount])
        self.assertEqual([code for code, _amount in self._discounts(self._nodes(xml, 'LineaDetalle')[0])], ['07'])
        other = self.env['discount.code'].search([('code', '=', '99')], limit=1)
        invoice, xml = self._send([self._line(11300), self._line(
            -1130, product=self.promo, discount_code_id=other.id, other_discount_code="Promo vinos & quesos")])
        self.assertEqual([code for code, _amount in self._discounts(self._nodes(xml, 'LineaDetalle')[0])], ['99'])
        self._assert_adds_up(invoice, xml)
        discount = self._line(-1130, product=self.promo, discount_code_id=other.id)
        invoice, xml = self._send([self._line(11300), discount])
        self.assertIsNone(xml)
        self.assertIn('99', invoice.einvoice_error_detail)
