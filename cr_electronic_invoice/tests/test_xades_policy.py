import base64
import datetime
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae
from ..xades.context2 import POLICY_V44, PolicyId2, PolicyId2Exception

NS = {'ds': 'http://www.w3.org/2000/09/xmldsig#', 'xades': 'http://uri.etsi.org/01903/v1.3.2#'}
SHA1 = 'http://www.w3.org/2000/09/xmldsig#sha1'
SHA256 = 'http://www.w3.org/2001/04/xmlenc#sha256'
POLICY_V42 = ('https://www.hacienda.go.cr/ATV/ComprobanteElectronico/docs/esquemas/2016/v4.2/'
              'ResolucionComprobantesElectronicosDGT-R-48-2016_4.2.pdf')


@tagged('post_install', '-at_install')
class TestXadesPolicy(TransactionCase):
    """Receipts are signed under the policy of Anexo 2 v4.4, and signing never goes to the network (T004276)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Firma de prueba')])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(7).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=30))
                .sign(key, hashes.SHA256()))
        cls.p12 = base64.b64encode(pkcs12.serialize_key_and_certificates(
            b'prueba', key, cert, None, serialization.BestAvailableEncryption(b'1234')))

    def _sign(self, **kwargs):
        # Any attempt to download the policy while signing fails the test
        with patch('urllib.request.urlopen', side_effect=AssertionError('network access while signing')):
            signed = api_facturae.sign_xml(
                self.p12, '1234', b'<FacturaElectronica><Clave>1</Clave></FacturaElectronica>', **kwargs)
        return etree.fromstring(signed)

    def _policy(self, root):
        return root.find('.//xades:SignaturePolicyIdentifier/xades:SignaturePolicyId', NS)

    def test_signs_with_the_policy_in_force(self):
        policy = self._policy(self._sign())
        self.assertEqual(policy.findtext('xades:SigPolicyId/xades:Identifier', namespaces=NS), POLICY_V44)
        self.assertEqual(
            POLICY_V44,
            'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/Resoluci%C3%B3n_General_sobre_disposiciones_'
            't%C3%A9cnicas_comprobantes_electr%C3%B3nicos_para_efectos_tributarios.pdf')
        self.assertEqual(policy.find('xades:SigPolicyHash/ds:DigestMethod', NS).get('Algorithm'), SHA256)
        self.assertEqual(policy.findtext('xades:SigPolicyHash/ds:DigestValue', namespaces=NS),
                         'DWxin1xWOeI8OuWQXazh4VjLWAaCLAA954em7DMh0h8=')
        # the rest of the signature is unchanged
        root = self._policy(self._sign()).getroottree().getroot()
        self.assertEqual(root.find('.//ds:SignatureMethod', NS).get('Algorithm'),
                         'http://www.w3.org/2001/04/xmldsig-more#rsa-sha256')
        self.assertTrue(root.findtext('.//ds:SignatureValue', namespaces=NS))

    def test_the_2016_policies_keep_their_sha1_digest(self):
        policy = self._policy(self._sign(policy_id=POLICY_V42))
        self.assertEqual(policy.findtext('xades:SigPolicyId/xades:Identifier', namespaces=NS), POLICY_V42)
        self.assertEqual(policy.find('xades:SigPolicyHash/ds:DigestMethod', NS).get('Algorithm'), SHA1)
        self.assertEqual(policy.findtext('xades:SigPolicyHash/ds:DigestValue', namespaces=NS),
                         'E9/BBP0G1Z3JJQzOpwqpJuf7xdY=')

    def test_an_unknown_policy_is_a_clear_error_not_a_download(self):
        with self.assertRaisesRegex(UserError, 'política de firma'):
            self._sign(policy_id='https://www.hacienda.go.cr/otra-politica.pdf')

    def test_strict_check_of_a_signed_receipt(self):
        root = self._sign()
        node = root.find('.//xades:SignaturePolicyIdentifier', NS)
        checker = PolicyId2()
        checker.check_strict = True
        self.assertIsNotNone(checker.calculate_policy_node(node, sign=False))
        node.find('.//xades:SigPolicyHash/ds:DigestValue', NS).text = 'E9/BBP0G1Z3JJQzOpwqpJuf7xdY='
        with self.assertRaises(PolicyId2Exception):
            checker.calculate_policy_node(node, sign=False)
        node.find('.//xades:SigPolicyId/xades:Identifier', NS).text = 'https://www.hacienda.go.cr/otra.pdf'
        with self.assertRaises(PolicyId2Exception):
            checker.calculate_policy_node(node, sign=False)
