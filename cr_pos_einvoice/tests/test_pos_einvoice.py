import base64
import datetime
import os
from unittest import SkipTest
from unittest.mock import patch
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from lxml import etree
from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.cr_electronic_invoice.models import api_facturae
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tools.misc import file_path

PIN = '1234'
XSD_DIR = 'cr_electronic_invoice/data/xsd-4.4'


def test_certificate():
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
class TestPosEinvoice(AccountTestInvoicingCommon):

    @classmethod
    @AccountTestInvoicingCommon.setup_country('cr')
    def setUpClass(cls):
        super().setUpClass()
        if 'number_electronic' in cls.env['pos.order']._fields:
            raise SkipTest("cr_electronic_invoice_pos numbers the sales of the point of sale")
        cls.env.user.group_ids |= cls.env.ref('point_of_sale.group_pos_manager')
        cr = cls.env.ref('base.cr')
        company = cls.company_data['company']
        district = cls.env['res.country.district'].search([], limit=1)
        address = {
            'district_id': district.id, 'county_id': district.county_id.id,
            'state_id': district.county_id.state_id.id, 'street': "Calle 1",
            'identification_id': cls.env['identification.type'].search([('code', '=', '02')], limit=1).id,
        }
        company.write({
            'frm_ws_ambiente': 'api-stag', 'signature': test_certificate(), 'frm_pin': PIN,
            'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'email': 'fe@example.com', 'phone': '+506 2222 2222',
            'activity_id': cls.env['economic.activity'].search([], limit=1).id, **address,
        })
        journal = cls.company_data['default_journal_sale']
        # the ten digits of the sequence; branch, terminal and document type are added by the key
        for kind in ('FE', 'TE', 'NC'):
            journal[f'{kind}_sequence_id'] = cls.env['ir.sequence'].create(
                {'name': kind, 'padding': 10, 'company_id': company.id})
        group = cls.env['account.tax.group'].create(
            {'name': "IVA de prueba", 'company_id': company.id, 'country_id': cr.id})
        tax = cls.env['account.tax'].create({
            'name': "IVA 13 de prueba", 'amount': 13, 'type_tax_use': 'sale', 'tax_code': '01', 'iva_tax_code': '08',
            'tax_group_id': group.id, 'country_id': cr.id, 'price_include_override': 'tax_included'})
        cls.product = cls.env['product.product'].create({
            'name': "Producto de prueba", 'cabys_code': '2421200000100', 'available_in_pos': True,
            'taxes_id': [Command.set(tax.ids)], 'list_price': 1000})
        cls.customer = cls.env['res.partner'].create(
            {'name': "Cliente de prueba", 'vat': '3101000099', 'email': 'cliente@example.com', **address})
        cash = cls.env['pos.payment.method'].create(
            {'name': "Efectivo de prueba", 'journal_id': cls.company_data['default_journal_cash'].id})
        cls.config = cls.env['pos.config'].create({
            'name': "Caja de prueba", 'invoice_journal_id': journal.id,
            'payment_method_ids': [Command.set(cash.ids)]})
        cls.cash = cash
        cls.card = cls.env['pos.payment.method'].create(
            {'name': "Tarjeta de prueba", 'journal_id': cls.company_data['default_journal_bank'].id,
             'cr_payment_method_id': cls.env.ref('cr_electronic_invoice.PaymentMethods_2').id})
        cls.on_account = cls.env['pos.payment.method'].create({'name': "A crédito de prueba"})
        cls.config.payment_method_ids |= cls.card | cls.on_account
        # the standard till asks for a customer to invoice: this one gave no identification, so gets a ticket
        cls.walk_in = cls.env['res.partner'].create({'name': "Cliente de contado"})
        # a health service at the reduced rate: its VAT is given back when it is paid by card
        reduced = tax.copy({'name': "IVA 4 de prueba", 'amount': 4, 'iva_tax_code': '04'})
        cls.health = cls.env['product.product'].create({
            'name': "Servicio de salud de prueba", 'cabys_code': '9312100000000', 'available_in_pos': True,
            'type': 'service', 'taxes_id': [Command.set(reduced.ids)], 'list_price': 1000,
            'iva_devuelto_tarjeta': True})

    def _sell(self, quantity=1, partner=False, refunded=None, to_invoice=True, payments=None, product=None):
        """A paid order as the till leaves it; nothing reaches Hacienda."""
        total = 1000 * quantity
        if not self.config.current_session_id:
            self.config.open_ui()
        product = product or self.product
        line = {'product_id': product.id, 'qty': quantity, 'price_unit': 1000,
                'tax_ids': [Command.set(product.taxes_id.ids)], 'price_subtotal_incl': total,
                'price_subtotal': self.company_data['company'].currency_id.round(
                    total / (1 + product.taxes_id.amount / 100))}
        if refunded:
            line['refunded_orderline_id'] = refunded.lines.id
        order = self.env['pos.order'].create({
            'session_id': self.config.current_session_id.id, 'partner_id': (partner or self.walk_in).id, 'lines': [Command.create(line)],
            'to_invoice': to_invoice, 'amount_total': total, 'amount_paid': 0, 'amount_return': 0,
            'amount_tax': total - line['price_subtotal']})
        for method, amount in payments or [(self.cash, total)]:
            order.add_payment({'pos_order_id': order.id, 'amount': amount, 'payment_method_id': method.id})
        order.action_pos_order_paid()
        if to_invoice:
            with patch.object(api_facturae, 'get_token_hacienda',
                              side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
                order._generate_pos_order_invoice()
        return order

    def _signed_xml(self, invoice, xsd_name):
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.generate_and_send_invoice()
        self.env.invalidate_all()  # the XML is saved as an attachment, behind the field's cache
        self.assertTrue(invoice.xml_comprobante, invoice.message_ids.mapped('body'))
        xml = etree.fromstring(base64.b64decode(invoice.xml_comprobante))
        schema = etree.XMLSchema(etree.parse(file_path(os.path.join(XSD_DIR, xsd_name))))
        schema.assertValid(xml)
        self.assertTrue(xml.xpath('//*[local-name()="SignatureValue"]'))
        return xml

    def _text(self, xml, name):
        return xml.xpath(f'//*[local-name()="{name}"]')[0].text

    def test_ticket_of_a_customer_without_identification(self):
        invoice = self._sell().account_move
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertEqual(len(invoice.number_electronic), 50)
        self.assertEqual(invoice.name, invoice.sequence)
        xml = self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(self._text(xml, 'Clave'), invoice.number_electronic)
        self.assertEqual(self._text(xml, 'TipoMedioPago'), '01')

    def test_invoice_of_an_identified_customer(self):
        sinpe = self.env.ref('cr_electronic_invoice.PaymentMethods_6')
        self.cash.cr_payment_method_id = sinpe
        invoice = self._sell(partner=self.customer).account_move
        self.assertEqual(invoice.tipo_documento, 'FE')
        xml = self._signed_xml(invoice, 'FacturaElectronica_V4.4.xsd')
        self.assertEqual(self._text(xml, 'TipoMedioPago'), sinpe.sequence)

    def test_the_change_is_not_part_of_the_cash_received(self):
        # 1000 paid with 600 by card and 1000 in cash, 600 of change: the card received more
        order = self._sell(payments=[(self.card, 600), (self.cash, 1000), (self.cash, -600)])
        self.assertEqual(order.account_move.payment_methods_id, self.env.ref('cr_electronic_invoice.PaymentMethods_2'))

    def test_sale_on_account_is_not_reported_as_card(self):
        invoice = self._sell(partner=self.customer, payments=[(self.on_account, 1000)]).account_move
        self.assertEqual(invoice.payment_methods_id, self.env.ref('cr_electronic_invoice.PaymentMethods_4'))

    def test_refund_is_a_credit_note_of_the_ticket(self):
        sale = self._sell()
        note = self._sell(quantity=-1, refunded=sale).account_move
        self.assertEqual(note.tipo_documento, 'NC')
        xml = self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')
        referred = xml.xpath('//*[local-name()="InformacionReferencia"]/*[local-name()="Numero"]')
        self.assertEqual([node.text for node in referred], [sale.account_move.number_electronic])
        self.assertFalse(xml.xpath('//*[local-name()="Receptor"]'), "a ticket has no receiver, nor has its note")
        self.assertEqual(note.reference_code_id.code, '01', 'the whole ticket is given back')

    def test_part_of_a_ticket_given_back_corrects_it(self):
        sale = self._sell(quantity=2)
        note = self._sell(quantity=-1, refunded=sale).account_move
        self.assertEqual(note.reference_code_id.code, '02')
        xml = self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')
        self.assertFalse(xml.xpath('//*[local-name()="Receptor"]'))

    def test_electronic_invoicing_disabled(self):
        self.company_data['company'].frm_ws_ambiente = 'disabled'
        invoice = self._sell().account_move
        self.assertEqual(invoice.state, 'posted')
        self.assertFalse(invoice.number_electronic)

    def _sync(self, quantity=1, partner=False, refunded=None, to_invoice=False, method=None, reference=False):
        """A paid order as the till sends it, at once or when the signal comes back."""
        total = 1000 * quantity
        if not self.config.current_session_id:
            self.config.open_ui()
        line = {'product_id': self.product.id, 'qty': quantity, 'price_unit': 1000, 'price_subtotal_incl': total,
                'tax_ids': [Command.set(self.product.taxes_id.ids)],
                'price_subtotal': self.company_data['company'].currency_id.round(total / 1.13)}
        if refunded:
            line['refunded_orderline_id'] = refunded.lines.id
        uid = str(uuid4())
        data = {
            'uuid': uid, 'name': uid, 'session_id': self.config.current_session_id.id, 'state': 'paid',
            'partner_id': partner and partner.id, 'to_invoice': to_invoice, 'date_order': fields.Datetime.now(),
            'amount_total': total, 'amount_paid': total, 'amount_return': 0,
            'amount_tax': total - line['price_subtotal'], 'lines': [Command.create(line)],
            'payment_ids': [Command.create({'amount': total, 'payment_method_id': (method or self.cash).id,
                                            'payment_ref_no': reference})]}
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            self.env['pos.order'].sync_from_ui([data])
        return self.env['pos.order'].search([('uuid', '=', uid)])

    def _sinpe(self, name="SINPE de prueba"):
        method = self.env['pos.payment.method'].create(
            {'name': name, 'journal_id': self.company_data['default_journal_bank'].id,
             'cr_payment_method_id': self.env.ref('cr_electronic_invoice.PaymentMethods_6').id})
        self.config.current_session_id.action_pos_session_closing_control()
        self.config.payment_method_ids |= method
        return method

    def test_each_payment_method_reaches_the_document_with_its_code(self):
        sinpe = self._sinpe()
        for method, code in ((self.cash, '01'), (self.card, '02'), (self.on_account, '04'), (sinpe, '06')):
            order = self._sell(partner=self.customer, payments=[(method, 1000)])
            xml = self._signed_xml(order.account_move, 'FacturaElectronica_V4.4.xsd')
            self.assertEqual(self._text(xml, 'TipoMedioPago'), code, method.name)

    def test_a_sinpe_reference_pays_one_sale(self):
        sinpe = self._sinpe()
        self.assertTrue(sinpe.cr_unique_reference)
        self.assertFalse(self.card.cr_unique_reference)
        other = self._sinpe("Otro SINPE de prueba")
        first = self._sync(method=sinpe, reference='AB123')
        Payment = self.env['pos.payment']
        self.assertEqual(Payment.cr_reference_used(sinpe.id, ' ab123 '), first.display_name)
        self.assertEqual(Payment.cr_reference_used(other.id, 'AB123'), first.display_name)
        self.assertFalse(Payment.cr_reference_used(sinpe.id, 'AB%'))
        self.assertFalse(Payment.cr_reference_used(sinpe.id, 'AB123', first.uuid), "its own sale")
        # a sale the till already charged is kept, with a note for who reconciles
        repeated = self._sync(method=other, reference='ab123 ')
        self.assertEqual((repeated.payment_ids.payment_ref_no, repeated.account_move.state), ('ab123', 'posted'))
        self.assertIn('Check both payments', ''.join(repeated.message_ids.mapped('body')))
        # anywhere else the repeated reference is rejected
        with self.assertRaisesRegex(ValidationError, 'already paid'), self.env.cr.savepoint():
            repeated.payment_ids.write({'payment_ref_no': 'AB123'})
        self.assertEqual(self._sync(method=sinpe, reference='AB124').account_move.state, 'posted')

    def test_other_methods_may_repeat_a_reference(self):
        self._sync(method=self.card, reference='123456')
        self.assertEqual(self._sync(method=self.card, reference='123456').account_move.state, 'posted')
        self.assertFalse(self.env['pos.payment'].cr_reference_used(self.card.id, '123456'))

    def test_sale_without_customer_is_a_ticket_of_the_final_consumer(self):
        order = self._sync()
        consumer = self.env.ref('cr_pos_einvoice.partner_final_consumer')
        self.assertEqual(order.partner_id, consumer)
        self.assertFalse(order.to_invoice, "the till must not download a PDF for it")
        invoice = order.account_move
        self.assertEqual((invoice.state, invoice.tipo_documento, invoice.partner_id), ('posted', 'TE', consumer))
        self.assertEqual(len(invoice.number_electronic), 50)
        xml = self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(self._text(xml, 'Clave'), invoice.number_electronic)

    def test_customer_without_asking_for_invoice_gets_a_ticket(self):
        order = self._sync(partner=self.customer)
        self.assertEqual(order.partner_id, self.customer)
        self.assertEqual(order.account_move.tipo_documento, 'TE')
        self._signed_xml(order.account_move, 'TiqueteElectronico_V4.4.xsd')

    def test_export_customer_without_asking_for_invoice_gets_an_export_invoice(self):
        journal = self.company_data['default_journal_sale']
        journal.FEE_sequence_id = self.env['ir.sequence'].create(
            {'name': 'FEE', 'padding': 10, 'company_id': journal.company_id.id})
        buyer = self.env['res.partner'].create(
            {'name': "Turista", 'export': True, 'country_id': self.env.ref('base.es').id})
        order = self._sync(partner=buyer)
        self.assertEqual(order.account_move.tipo_documento, 'FEE')
        self._signed_xml(order.account_move, 'FacturaElectronicaExportacion_V4.4.xsd')

    def test_customer_asking_for_invoice(self):
        order = self._sync(partner=self.customer, to_invoice=True)
        self.assertTrue(order.to_invoice)
        self.assertEqual(order.account_move.tipo_documento, 'FE')
        self._signed_xml(order.account_move, 'FacturaElectronica_V4.4.xsd')

    def test_return_of_a_ticket_without_asking_for_invoice(self):
        sale = self._sync()
        note = self._sync(quantity=-1, partner=sale.partner_id, refunded=sale).account_move
        self.assertEqual(note.tipo_documento, 'NC')
        self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')

    def test_return_of_a_sale_without_document(self):
        sale = self._sell(to_invoice=False)
        self.assertFalse(self._sync(quantity=-1, partner=sale.partner_id, refunded=sale).account_move)

    def test_no_ticket_with_electronic_invoicing_disabled(self):
        self.company_data['company'].frm_ws_ambiente = 'disabled'
        order = self._sync()
        self.assertFalse(order.account_move)
        self.assertFalse(order.partner_id)

    def test_the_session_closes_with_its_tickets(self):
        self._sync()
        self._sync(partner=self.customer)
        session = self.config.current_session_id
        session.action_pos_session_closing_control()
        self.assertEqual(session.state, 'closed')

    def _moved(self):
        """Units of the product that left, once the session is closed."""
        session = self.config.current_session_id
        session.action_pos_session_closing_control()
        self.assertEqual(session.state, 'closed')
        return sum(self.env['stock.move'].search([('product_id', '=', self.product.id)]).mapped('product_uom_qty'))

    def test_the_stock_of_a_ticket_leaves_once(self):
        self.company_data['company'].anglo_saxon_accounting = True
        self.config.open_ui()
        self.config.current_session_id.update_stock_at_closing = True
        self._sync()
        self.assertEqual(self._moved(), 1)

    def test_a_document_that_cannot_be_made_does_not_hold_the_sale(self):
        legal_id = self.customer.vat
        self.customer.vat = '12345'
        order = self._sync(partner=self.customer)
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.account_move)
        self.assertTrue(order.cr_ticket_error)
        self.customer.vat = legal_id
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            order.action_pos_order_invoice()
        self.assertEqual(order.account_move.state, 'posted')
        self.assertFalse(order.cr_ticket_error)

    def test_return_and_sale_in_one_order_is_left_to_correct(self):
        sale = self._sync()
        total = 1000
        line = {'product_id': self.product.id, 'price_unit': 1000,
                'tax_ids': [Command.set(self.product.taxes_id.ids)]}
        net = self.company_data['company'].currency_id.round(total / 1.13)
        order = self.env['pos.order'].create({
            'session_id': self.config.current_session_id.id, 'amount_total': total, 'amount_paid': 0,
            'amount_return': 0, 'amount_tax': total - net, 'lines': [
                Command.create({**line, 'qty': -1, 'price_subtotal': -net, 'price_subtotal_incl': -total,
                                'refunded_orderline_id': sale.lines.id}),
                Command.create({**line, 'qty': 2, 'price_subtotal': 2 * net, 'price_subtotal_incl': 2 * total})]})
        order.add_payment({'pos_order_id': order.id, 'amount': total, 'payment_method_id': self.cash.id})
        order._process_saved_order(False)
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.account_move)
        self.assertTrue(order.cr_ticket_error)

    def test_the_final_consumer_stays_anonymous(self):
        consumer = self.env.ref('cr_pos_einvoice.partner_final_consumer')
        for values in ({'vat': '3101000098'}, {'email': 'x@example.com'}):
            with self.assertRaises(UserError):
                consumer.write(values)
        with self.assertRaises(UserError):
            consumer.unlink()

    def _notes(self, move):
        return ' '.join(str(body) for body in move.message_ids.mapped('body'))

    def test_card_sale_gives_back_the_reduced_vat(self):
        invoice = self._sell(product=self.health, payments=[(self.card, 1000)]).account_move
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertAlmostEqual(invoice.amount_total, 961.54, 2)
        self.assertAlmostEqual(sum(invoice.line_ids.mapped('balance')), 0)
        xml = self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        self.assertAlmostEqual(float(self._text(xml, 'TotalIVADevuelto')), 38.46, 2)
        self.assertAlmostEqual(float(self._text(xml, 'TotalComprobante')), 961.54, 2)
        # the till charged 1000: what was given back stays as the customer's credit, and the session still closes
        session = self.config.current_session_id
        session.action_pos_session_closing_control()
        self.assertEqual(session.state, 'closed')

    def test_refund_gives_back_the_same_amount_as_the_sale(self):
        sale = self._sell(product=self.health, payments=[(self.card, 1000)])
        # given back in cash: the note mirrors the document it reverses
        note = self._sell(quantity=-1, refunded=sale, product=self.health).account_move
        self.assertAlmostEqual(note.amount_total, sale.account_move.amount_total)
        self.assertEqual(note.reference_code_id, self.env.ref('cr_electronic_invoice.ReferenceCode_1'))
        self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')

    def _assert_not_electronic(self, note):
        self.assertEqual(note.state, 'posted')
        self.assertEqual(note.tipo_documento, 'disabled')
        self.assertFalse(note.number_electronic)
        self.assertIn('Hacienda', self._notes(note))
        note.generate_and_send_invoice()
        self.assertEqual(note.state_tributacion, 'na')

    def test_refund_of_a_sale_made_with_electronic_invoicing_disabled(self):
        company = self.company_data['company']
        company.frm_ws_ambiente = 'disabled'
        sale = self._sell()
        company.frm_ws_ambiente = 'api-stag'
        self._assert_not_electronic(self._sell(quantity=-1, refunded=sale).account_move)

    def test_invoiced_refund_of_a_sale_without_invoice(self):
        sale = self._sell(to_invoice=False)
        self._assert_not_electronic(self._sell(quantity=-1, refunded=sale).account_move)

    def test_customer_without_identification_type_gets_a_ticket(self):
        self.customer.identification_id = False
        sale = self._sell(partner=self.customer)
        invoice = sale.account_move
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertIn('identification', self._notes(invoice))
        self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        note = self._sell(quantity=-1, partner=self.customer, refunded=sale).account_move
        self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')

    def test_export_customer_gets_an_export_invoice(self):
        journal = self.company_data['default_journal_sale']
        journal.FEE_sequence_id = self.env['ir.sequence'].create(
            {'name': 'FEE', 'padding': 10, 'company_id': journal.company_id.id})
        buyer = self.env['res.partner'].create({
            'name': "Cliente del exterior", 'export': True, 'vat': 'ES12345678',
            'country_id': self.env.ref('base.es').id, 'email': 'export@example.com',
            'identification_id': self.env['identification.type'].search([('code', '=', '05')], limit=1).id})
        invoice = self._sell(partner=buyer).account_move
        self.assertEqual(invoice.tipo_documento, 'FEE')
        self._signed_xml(invoice, 'FacturaElectronicaExportacion_V4.4.xsd')

    def test_export_customer_without_tax_id(self):
        journal = self.company_data['default_journal_sale']
        journal.FEE_sequence_id = self.env['ir.sequence'].create(
            {'name': 'FEE', 'padding': 10, 'company_id': journal.company_id.id})
        buyer = self.env['res.partner'].create(
            {'name': "Turista", 'export': True, 'country_id': self.env.ref('base.es').id})
        invoice = self._sell(partner=buyer).account_move
        self.assertEqual(invoice.tipo_documento, 'FEE')
        self._signed_xml(invoice, 'FacturaElectronicaExportacion_V4.4.xsd')

    def test_rejected_ticket_of_a_customer_without_identification_type_is_replaced(self):
        self.customer.identification_id = False
        invoice = self._sell(partner=self.customer).account_move
        rejected_key = invoice.number_electronic
        invoice.state_tributacion = 'rechazado'
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.action_cr_einvoice_replace()
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertNotEqual(invoice.number_electronic, rejected_key)

    def test_invoice_address_gets_the_invoice_of_its_company(self):
        address = self.env['res.partner'].create(
            {'name': "Facturación", 'type': 'invoice', 'parent_id': self.customer.id})
        invoice = self._sell(partner=address).account_move
        self.assertEqual(invoice.partner_id, self.customer)
        self.assertEqual(invoice.tipo_documento, 'FE')

    def test_new_sale_of_an_exchange_keeps_its_own_means_of_payment(self):
        sale = self._sell(payments=[(self.cash, 1000)])
        card_method = self.card._cr_hacienda_payment_method()
        exchange = self._sell(quantity=2, payments=[(self.card, 2000)], to_invoice=False)
        exchange.lines.refunded_orderline_id = sale.lines
        self.assertEqual(exchange._prepare_invoice_vals()['payment_methods_id'], card_method.id)

    def test_return_without_the_original_sale_says_so(self):
        note = self._sell(quantity=-1).account_move
        self._assert_not_electronic(note)
        self.assertIn("not linked to the sale", self._notes(note))

    def test_journal_without_sequence_says_so(self):
        self.company_data['default_journal_sale'].TE_sequence_id = False
        invoice = self._sell().account_move
        self.assertEqual(invoice.state, 'posted')
        self.assertFalse(invoice.number_electronic)
        self.assertIn('sequence', self._notes(invoice))

    def test_an_asked_invoice_that_cannot_be_made_does_not_lose_the_sale(self):
        self.customer.vat = '12345'
        order = self._sync(partner=self.customer, to_invoice=True)
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.account_move)
        self.assertTrue(order.to_invoice)
        self.assertTrue(order.cr_ticket_error)
        self.assertTrue(order.picking_ids or order.session_id.update_stock_at_closing)

    def test_left_out_of_hacienda_and_posted_again(self):
        journal = self.company_data['default_journal_sale']
        ticket_sequence = journal.TE_sequence_id
        journal.TE_sequence_id = False
        invoice = self._sell().account_move
        self.assertEqual(invoice.tipo_documento, 'disabled')
        journal.TE_sequence_id = ticket_sequence
        invoice.button_draft()
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.action_post()
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertEqual(len(invoice.number_electronic), 50)

    def test_a_ticket_left_out_and_posted_again_stays_a_ticket(self):
        journal = self.company_data['default_journal_sale']
        ticket_sequence = journal.TE_sequence_id
        journal.TE_sequence_id = False
        invoice = self._sync(partner=self.customer).account_move
        self.assertEqual(invoice.tipo_documento, 'disabled')
        journal.TE_sequence_id = ticket_sequence
        invoice.button_draft()
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.action_post()
        self.assertEqual(invoice.tipo_documento, 'TE')

    def test_sale_on_account_is_a_credit_sale(self):
        self.assertFalse(self.customer.property_payment_term_id)
        invoice = self._sell(partner=self.customer, payments=[(self.on_account, 1000)]).account_move
        self.assertEqual(invoice.invoice_payment_term_id,
                         self.env.ref('cr_pos_einvoice.payment_term_on_account'))
        xml = self._signed_xml(invoice, 'FacturaElectronica_V4.4.xsd')
        self.assertEqual(self._text(xml, 'CondicionVenta'), '02')
        self.assertEqual(self._text(xml, 'PlazoCredito'), '8')

    def test_sale_on_account_keeps_the_credit_term_of_the_customer(self):
        term = self.env.ref('cr_pos_einvoice.payment_term_on_account').copy({'name': "Crédito de prueba"})
        term.line_ids.nb_days = 15
        self.customer.property_payment_term_id = term
        invoice = self._sell(partner=self.customer, payments=[(self.on_account, 1000)]).account_move
        self.assertEqual(invoice.invoice_payment_term_id, term)
        xml = self._signed_xml(invoice, 'FacturaElectronica_V4.4.xsd')
        self.assertEqual(self._text(xml, 'CondicionVenta'), '02')
        self.assertEqual(self._text(xml, 'PlazoCredito'), '15')

    def test_ticket_on_account_from_the_till_is_a_credit_sale(self):
        """The cashier asks for no invoice: the ticket states the sale condition and the term too."""
        invoice = self._sync(partner=self.customer, method=self.on_account).account_move
        xml = self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(self._text(xml, 'CondicionVenta'), '02')
        self.assertEqual(self._text(xml, 'PlazoCredito'), '8')

    def _payment_term(self, days):
        line = {'value': 'percent', 'value_amount': 100, 'nb_days': days}
        return self.env['account.payment.term'].create({
            'name': f"Plazo de prueba {days}", 'line_ids': [Command.clear(), Command.create(line)]})

    def test_sale_on_account_replaces_an_immediate_term_without_sale_condition(self):
        self.customer.property_payment_term_id = self._payment_term(0)
        invoice = self._sell(partner=self.customer, payments=[(self.on_account, 1000)]).account_move
        self.assertEqual(invoice.invoice_payment_term_id,
                         self.env.ref('cr_pos_einvoice.payment_term_on_account'))

    def test_sale_on_account_does_not_replace_a_term_without_sale_condition(self):
        term = self._payment_term(60)
        self.customer.property_payment_term_id = term
        order = self._sync(partner=self.customer, method=self.on_account)
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.account_move)
        self.assertIn(term.name, order.cr_ticket_error)

    def test_a_cash_sale_has_no_credit_term(self):
        invoice = self._sell(partner=self.customer).account_move
        self.assertFalse(invoice.invoice_payment_term_id)

    def test_means_of_payment_without_a_hacienda_method(self):
        transfer = self.env.ref('cr_electronic_invoice.PaymentMethods_4')
        self.card.cr_payment_method_id = False
        self.assertEqual(self.card._cr_hacienda_payment_method(), transfer)
        self.assertEqual(self.cash._cr_hacienda_payment_method(),
                         self.env.ref('cr_electronic_invoice.PaymentMethods_1'))
