import base64
import datetime
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae


@tagged('post_install', '-at_install')
class TestP12Key(TransactionCase):
    """A PIN that does not open the company's .p12 gives a readable error, not a traceback."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Llave de prueba')])
        now = datetime.datetime.now(datetime.timezone.utc)
        cls.not_after = now + datetime.timedelta(days=365)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(1).not_valid_before(now).not_valid_after(cls.not_after)
                .sign(key, hashes.SHA256()))
        cls.p12 = base64.b64encode(pkcs12.serialize_key_and_certificates(
            b'prueba', key, cert, None, serialization.BestAvailableEncryption(b'1234')))

    def test_right_pin(self):
        expiration = api_facturae.p12_expiration_date(self.p12, '1234')
        self.assertEqual(expiration.date(), self.not_after.date())

    def test_wrong_pin_is_a_user_error(self):
        for pin in ('9999', ''):
            with self.assertRaisesRegex(UserError, 'el PIN no corresponde'):
                api_facturae.p12_expiration_date(self.p12, pin)

    def test_not_a_key_file_is_a_user_error(self):
        with self.assertRaisesRegex(UserError, 'el PIN no corresponde'):
            api_facturae.p12_expiration_date(base64.b64encode(b'no es una llave'), '1234')

    def test_signing_with_a_wrong_pin_is_a_user_error(self):
        with self.assertRaisesRegex(UserError, 'el PIN no corresponde'):
            api_facturae.sign_xml(self.p12, '9999', '<FacturaElectronica/>')

    def test_saving_the_key_keeps_its_due_date(self):
        company = self.env['res.company'].create({'name': "Compañía de la llave de prueba"})
        company.write({'signature': self.p12})
        self.assertFalse(company.date_expiration_sign, "no PIN yet: nothing to read")
        company.write({'frm_pin': '9999'})
        self.assertFalse(company.date_expiration_sign, "the PIN does not open the key: saved all the same")
        self.assertEqual(company.get_days_left(), -1)
        self.assertIn('revise la llave y el PIN', company.get_message_to_send())
        company.write({'frm_pin': '1234'})
        self.assertEqual(company.date_expiration_sign.date(), self.not_after.date())
        self.assertGreater(company.get_days_left(), 300)
        company.write({'signature': False})
        self.assertFalse(company.date_expiration_sign)

    def test_a_file_without_certificate_does_not_stop_the_save(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        p12 = base64.b64encode(pkcs12.serialize_key_and_certificates(
            b'prueba', key, None, None, serialization.BestAvailableEncryption(b'1234')))
        with self.assertRaisesRegex(UserError, 'el PIN no corresponde'):
            api_facturae.p12_expiration_date(p12, '1234')
        company = self.env['res.company'].create({'name': "Compañía sin certificado de prueba"})
        company.write({'signature': p12, 'frm_pin': '1234'})
        self.assertFalse(company.date_expiration_sign)

    def test_a_key_that_could_not_be_read_is_announced(self):
        user = self.env['res.users'].create(
            {'name': "Aviso de prueba", 'login': 'aviso.llave@example.com', 'email': 'aviso.llave@example.com'})
        self.env['res.company'].search([]).write({'range_days': 0})
        company = self.env['res.company'].create({'name': "Compañía con PIN malo de prueba"})
        company.write({'send_user_ids': [Command.set(user.ids)], 'range_days': 5, 'date_expiration_sign': False})
        send = 'odoo.addons.mail.models.mail_template.MailTemplate.send_mail'
        with patch(send) as sent:
            self.env['res.company']._cron_send_email_notifications()
        sent.assert_not_called()  # without a key there is nothing to announce
        company.write({'signature': self.p12, 'frm_pin': '9999'})
        with patch(send, autospec=True) as sent:
            self.env['res.company']._cron_send_email_notifications()
        sent.assert_called_once()
        # the message is about that company, not about the recipient's own one
        context = sent.call_args.args[0].env.context
        message = user.company_id.with_context(context).get_message_to_send()
        self.assertTrue(message.startswith(company.name), message)
        self.assertIn('revise la llave y el PIN', message)
