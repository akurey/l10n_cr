import base64
import datetime

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon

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


class CrPosCase(AccountTestInvoicingCommon):
    """A Costa Rican till that issues electronic documents."""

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
