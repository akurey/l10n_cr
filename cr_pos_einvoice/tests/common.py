import base64
import datetime
import os
from unittest import SkipTest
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


def skip_when_till_rules_replaced(env, standard_rules=True):
    """These tests describe the document rules of the standard till (an order marked `to_invoice` asks for an
    invoice, any payment reference is taken). A module that replaces those rules marks the model with
    `_cr_pos_einvoice_standard_rules = False` and tests its own rules with a subclass that sets
    `standard_rules = False`."""
    replaced = not getattr(env['pos.order'], '_cr_pos_einvoice_standard_rules', True)
    if standard_rules and replaced:
        raise SkipTest("another module replaces the document rules of the till; it tests its own")


class PosEinvoiceCommon(AccountTestInvoicingCommon):
    standard_rules = True  # False in a subclass that tests the rules of a module that replaces them

    @classmethod
    @AccountTestInvoicingCommon.setup_country('cr')
    def setUpClass(cls):
        super().setUpClass()
        if 'number_electronic' in cls.env['pos.order']._fields:
            raise SkipTest("cr_electronic_invoice_pos numbers the sales of the point of sale")
        skip_when_till_rules_replaced(cls.env, cls.standard_rules)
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

    def _till_values(self, to_invoice):
        """What else the till of a module that replaces the standard rules sends with an order."""
        return {}

    def _till_reference(self, method):
        """The reference a module that replaces the standard rules asks of the payment (the standard till takes none)."""
        return False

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
            'amount_tax': total - line['price_subtotal'], **self._till_values(to_invoice)})
        for method, amount in payments or [(self.cash, total)]:
            order.add_payment({'pos_order_id': order.id, 'amount': amount, 'payment_method_id': method.id,
                               'payment_ref_no': self._till_reference(method)})
        order.action_pos_order_paid()
        if to_invoice:
            self._invoice_without_hacienda(order)
        return order

    def _invoice_without_hacienda(self, order):
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            order._generate_pos_order_invoice()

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
