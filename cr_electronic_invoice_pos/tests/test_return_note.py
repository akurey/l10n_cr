import base64
import datetime
import os
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from lxml import etree
from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.cr_electronic_invoice.models import api_facturae
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools.misc import file_path

PIN = '1234'


def signing_certificate():
    """A self-signed .p12: Hacienda would refuse it, the signature itself is real."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Llave de prueba')])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=365))
            .sign(key, hashes.SHA256()))
    return base64.b64encode(pkcs12.serialize_key_and_certificates(
        b'prueba', key, cert, None, serialization.BestAvailableEncryption(PIN.encode())))


@tagged('post_install', '-at_install')
class TestReturnNote(AccountTestInvoicingCommon):
    """A return made on the standard till only links the sale by its lines: it is that sale's credit note."""

    @classmethod
    @AccountTestInvoicingCommon.setup_country('cr')
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids |= cls.env.ref('point_of_sale.group_pos_manager')
        company = cls.company_data['company']
        district = cls.env['res.country.district'].search([], limit=1)
        address = {
            'district_id': district.id, 'county_id': district.county_id.id,
            'state_id': district.county_id.state_id.id, 'street': "Calle 1",
            'identification_id': cls.env['identification.type'].search([('code', '=', '02')], limit=1).id,
        }
        company.write({
            'frm_ws_ambiente': 'api-stag', 'signature': signing_certificate(), 'frm_pin': PIN,
            'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'email': 'fe@example.com', 'phone': '+506 2222 2222',
            'activity_id': cls.env['economic.activity'].search([], limit=1).id, **address,
        })
        group = cls.env['account.tax.group'].create(
            {'name': "IVA de prueba", 'company_id': company.id, 'country_id': cls.env.ref('base.cr').id})
        tax = cls.env['account.tax'].create({
            'name': "IVA 13 de prueba", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01', 'iva_tax_code': '08',
            'tax_group_id': group.id, 'country_id': cls.env.ref('base.cr').id,
            'price_include_override': 'tax_included'})
        cls.product = cls.env['product.product'].create({
            'name': "Producto de prueba", 'cabys_code': '2421200000100', 'available_in_pos': True,
            'taxes_id': [Command.set(tax.ids)], 'list_price': 1000})
        cls.customer = cls.env['res.partner'].create(
            {'name': "Cliente de prueba", 'vat': '3101000099', 'email': 'cliente@example.com', **address})
        cls.cash = cls.env['pos.payment.method'].create(
            {'name': "Efectivo de prueba", 'journal_id': cls.company_data['default_journal_cash'].id})
        cls.config = cls.env['pos.config'].create({
            'name': "Caja de prueba", 'invoice_journal_id': cls.company_data['default_journal_sale'].id,
            'payment_method_ids': [Command.set(cls.cash.ids)]})

    def _sell(self, quantity, partner=False, refunded=None, to_invoice=False):
        """A paid order as the till leaves it."""
        if not self.config.current_session_id:
            self.config.open_ui()
        total = 1000 * quantity
        line = {'product_id': self.product.id, 'qty': quantity, 'price_unit': 1000,
                'tax_ids': [Command.set(self.product.taxes_id.ids)], 'price_subtotal_incl': total,
                'price_subtotal': self.company_data['company'].currency_id.round(total / 1.13)}
        if refunded:
            line['refunded_orderline_id'] = refunded.lines.id
        order = self.env['pos.order'].create({
            'session_id': self.config.current_session_id.id, 'partner_id': partner and partner.id,
            'lines': [Command.create(line)], 'to_invoice': to_invoice, 'amount_total': total,
            'amount_paid': 0, 'amount_return': 0, 'amount_tax': total - line['price_subtotal']})
        order.add_payment({'pos_order_id': order.id, 'amount': total, 'payment_method_id': self.cash.id})
        order.action_pos_order_paid()
        return order

    def test_an_invoice_of_the_till_confirmed_again_takes_no_key_of_its_own(self):
        journal = self.company_data['default_journal_sale']
        journal.FE_sequence_id = self.env['ir.sequence'].create({'name': "FE de prueba", 'padding': 10})
        order = self._sell(1, self.customer, to_invoice=True)
        order._generate_pos_order_invoice()
        invoice = order.account_move
        self.assertTrue(order.number_electronic)
        self.assertFalse(invoice.number_electronic)
        # the point of sale lets nobody reset an invoice while its session is open
        order.session_id.state = 'closed'
        invoice.button_draft()
        self.assertEqual(invoice.state, 'draft')
        invoice.action_post()
        self.assertEqual(invoice.state, 'posted')
        self.assertFalse(invoice.number_electronic, "the document of the sale is the order's")
        self.assertTrue(invoice.message_ids.filtered(lambda m: order.name in (m.body or '')))

    def _invoiced_sale(self):
        """A sale with its invoice: the document Hacienda gets is the one of the order."""
        self.company_data['default_journal_sale'].NC_sequence_id = self.env['ir.sequence'].create(
            {'name': "NC de prueba", 'padding': 10})
        order = self._sell(2, self.customer, to_invoice=True)
        order._generate_pos_order_invoice()
        self.assertTrue(order.number_electronic)
        return order

    def _reversal(self, invoice):
        return self.env['account.move.reversal'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({
                'journal_id': invoice.journal_id.id,
                'reference_code_id': self.env['reference.code'].search([('code', '=', '01')], limit=1).id,
                'reference_document_id': self.env['reference.document'].search([('code', '=', '01')], limit=1).id})

    def test_no_credit_note_by_hand_for_an_invoice_of_the_till(self):
        order = self._invoiced_sale()
        wizard = self._reversal(order.account_move)
        note = self.env['account.move'].browse(wizard.refund_moves()['res_id'])
        with self.assertRaisesRegex(UserError, order.name):
            note.action_post()
        with self.assertRaisesRegex(UserError, order.name):
            note._post()

    def test_no_reverse_and_modify_of_an_invoice_of_the_till(self):
        order = self._invoiced_sale()
        with self.assertRaisesRegex(UserError, order.name):
            self._reversal(order.account_move).modify_moves()

    def test_the_till_returns_an_invoiced_sale(self):
        sale = self._invoiced_sale()
        sale.session_id.state = 'opened'
        note = self._sell(-2, partner=self.customer, refunded=sale, to_invoice=True)
        note._generate_pos_order_invoice()
        self.assertEqual((note.tipo_documento, note.pos_order_id), ('NC', sale))
        self.assertEqual(note.account_move.state, 'posted')

    def test_a_rejected_sale_is_reversed_from_its_invoice(self):
        order = self._invoiced_sale()
        order.state_tributacion = 'rechazado'
        wizard = self._reversal(order.account_move)
        note = self.env['account.move'].browse(wizard.refund_moves()['res_id'])
        note.action_post()
        self.assertEqual(note.state, 'posted')

    def _reissued_sale(self):
        """Hacienda rejected the ticket of the till: its invoice was confirmed again and took a key of its own."""
        self.company_data['default_journal_sale'].FE_sequence_id = self.env['ir.sequence'].create(
            {'name': "FE de prueba", 'padding': 10})
        sale = self._invoiced_sale()
        sale.state_tributacion = 'rechazado'
        session = sale.session_id
        session.state = 'closed'  # the point of sale lets nobody reset an invoice while its session is open
        sale.account_move.button_draft()
        sale.account_move.action_post()
        self.assertEqual(len(sale.account_move.number_electronic or ''), 50)
        return sale

    def test_the_return_of_a_reissued_sale_refers_to_its_invoice(self):
        sale = self._reissued_sale()
        for to_invoice in (False, True):
            note = self._sell(-1, partner=self.customer, refunded=sale, to_invoice=to_invoice)
            if to_invoice:
                note._generate_pos_order_invoice()
                self.assertFalse(note.account_move.number_electronic, "the note is the order's, once")
            self.assertEqual((note.tipo_documento, note.pos_order_id, note.reference_code_id.code), ('NC', sale, '06'))
            self.assertEqual(note.number_electronic[29:31], '03')
            self._send()
            xml = self._note(note)
            self.assertEqual(self._reference(xml, 'TipoDocIR'), '01')
            self.assertEqual(self._reference(xml, 'Numero'), sale.account_move.number_electronic)

    def test_a_reissued_invoice_that_was_rejected_too_is_not_referred_to(self):
        sale = self._reissued_sale()
        sale.account_move.state_tributacion = 'rechazado'
        note = self._sell(-1, partner=self.customer, refunded=sale)
        self.assertFalse(note.number_electronic or note.pos_order_id)

    def _send(self):
        """The till's cron, with Hacienda's answer faked."""
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token de prueba'), \
                patch.object(api_facturae, 'send_xml_fe', return_value={'status': 202, 'text': ''}):
            self.env['pos.order']._validahacienda_pos(20)

    def _note(self, order):
        self.env.invalidate_all()  # the XML is saved as an attachment, behind the field's cache
        self.assertEqual(order.state_tributacion, 'procesando')
        xml = etree.fromstring(base64.b64decode(order.xml_comprobante))
        schema = etree.XMLSchema(etree.parse(file_path(os.path.join(
            'cr_electronic_invoice/data/xsd-4.4', 'NotaCreditoElectronica_V4.4.xsd'))))
        schema.assertValid(xml)
        self.assertTrue(xml.xpath('//*[local-name()="SignatureValue"]'))
        return xml

    def _text(self, xml, name):
        return xml.xpath(f'//*[local-name()="{name}"]')[0].text

    def _reference(self, xml, name):
        return xml.xpath(f'//*[local-name()="InformacionReferencia"]/*[local-name()="{name}"]')[0].text

    def test_the_return_of_part_of_a_ticket(self):
        sale = self._sell(2)
        note = self._sell(-1, refunded=sale)
        self.assertEqual((note.tipo_documento, note.pos_order_id, note.reference_code_id.code), ('NC', sale, '06'))
        self.assertEqual(note.number_electronic[29:31], '03', 'the code of the credit note in the key')
        self._send()
        xml = self._note(note)
        self.assertFalse(xml.xpath('//*[local-name()="Receptor"]'), "a ticket has no receiver, nor has its note")
        self.assertEqual(self._reference(xml, 'TipoDocIR'), '04')
        self.assertEqual(self._reference(xml, 'Numero'), sale.number_electronic)
        self.assertEqual(self._reference(xml, 'Codigo'), '06')

    def test_the_annulment_of_an_invoice(self):
        sale = self._sell(2, partner=self.customer)
        self.assertEqual(sale.tipo_documento, 'FE')
        note = self._sell(-2, partner=self.customer, refunded=sale)
        self.assertEqual((note.tipo_documento, note.pos_order_id, note.reference_code_id.code), ('NC', sale, '01'))
        self._send()
        xml = self._note(note)
        self.assertEqual(self._reference(xml, 'TipoDocIR'), '01')
        self.assertEqual(self._reference(xml, 'Numero'), sale.number_electronic)
        self.assertEqual(xml.xpath('//*[local-name()="Receptor"]/*[local-name()="Nombre"]')[0].text,
                         self.customer.name)

    def test_an_invoiced_return_is_still_the_note_of_the_ticket(self):
        """Its invoice is posted without a key: the note of the order is the only one Hacienda gets."""
        sale = self._sell(1, partner=self.customer)
        note = self._sell(-1, partner=self.customer, refunded=sale, to_invoice=True)
        self.assertEqual((note.tipo_documento, note.pos_order_id), ('NC', sale))
        self.assertEqual(note.number_electronic[29:31], '03')
        self.assertFalse(note.account_move.number_electronic)

    def test_the_note_of_an_invoice_goes_to_its_customer(self):
        sale = self._sell(2, partner=self.customer)
        note = self._sell(-1, refunded=sale)
        self.assertEqual(note.partner_id, self.customer)

    def test_a_return_of_a_rejected_sale_takes_no_key(self):
        sale = self._sell(1)
        sale.state_tributacion = 'rechazado'
        note = self._sell(-1, refunded=sale)
        self.assertFalse(note.number_electronic or note.pos_order_id)

    def test_a_note_of_a_sale_without_key_does_not_stop_the_others(self):
        sale = self._sell(1)
        note = self._sell(-1, refunded=sale)
        other = self._sell(1)
        sale.write({'number_electronic': False, 'state_tributacion': 'aceptado'})
        self._send()
        self.assertEqual((note.state_tributacion, other.state_tributacion), ('error', 'procesando'))

    def test_the_reference_of_a_sale_not_yet_sent_is_dated_by_its_key(self):
        sale = self._sell(1)
        note = self._sell(-1, refunded=sale)
        note.date_order = fields.Datetime.subtract(sale.date_order, days=1)  # the cron takes the note first
        self._send()
        date = self._text(self._note(note), 'FechaEmisionIR')
        key = sale.number_electronic
        self.assertTrue(date.startswith(f'20{key[7:9]}-{key[5:7]}-{key[3:5]}T'), date)
