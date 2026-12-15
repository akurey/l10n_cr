# Lib to sign Xades-EPES xml docx
# 2019 por Ricardo Vong <rvong@indelsacr.com>
# Based on Tobella's original Xades implementation

from .tobella_xades.constants import NS_MAP, EtsiNS, MAP_HASHLIB
from .tobella_xades import XAdESContext, PolicyId, template, constants
import xmlsig
from base64 import b64encode
import logging
import datetime
import pytz
import random
from . import get_reversed_rdns_name

__all__ = ['XAdESContext2', 'PolicyId2', 'POLICY_V44',
           'PolicyId2Exception', 'create_xades_epes_signature']

logger = logging.getLogger(__name__)


def create_xades_epes_signature(sign_date=datetime.datetime.now(pytz.timezone('UTC'))):
    min = 1
    max = 9999

    signature_id = 'Signature-{:04d}'.format(random.randint(min, max))
    signed_properties_id = 'SignedProperties-' + signature_id
    key_info_id = 'KeyInfoId-' + signature_id
    reference_id = 'Reference-{:04d}'.format(random.randint(min, max))
    # F841 local variable 'object_id' is assigned to but never used
    # object_id = 'XadesObjectId-{:04d}'.format(random.randint(min, max))

    signature = xmlsig.template.create(
        xmlsig.constants.TransformInclC14N,
        xmlsig.constants.TransformRsaSha256,
        signature_id
    )

    # Reference to Document Digest
    ref = xmlsig.template.add_reference(
        signature, xmlsig.constants.TransformSha256, reference_id, uri="")
    xmlsig.template.add_transform(ref, xmlsig.constants.TransformEnveloped)
    xmlsig.template.add_transform(ref, xmlsig.constants.TransformInclC14N)
    # Reference to KeyInfo Digest
    ref = xmlsig.template.add_reference(signature, xmlsig.constants.TransformSha256, 'ReferenceKeyInfo',
                                        uri='#' + key_info_id)
    xmlsig.template.add_transform(ref, xmlsig.constants.TransformInclC14N)
    # Reference to the SignedProperties Digest
    ref = xmlsig.template.add_reference(signature, xmlsig.constants.TransformSha256,
                                        uri='#' + signed_properties_id,
                                        uri_type='http://uri.etsi.org/01903#SignedProperties')
    xmlsig.template.add_transform(ref, xmlsig.constants.TransformInclC14N)

    ki = xmlsig.template.ensure_key_info(signature, name=key_info_id)
    x509_data = xmlsig.template.add_x509_data(ki)

    xmlsig.template.x509_data_add_certificate(x509_data)
    xmlsig.template.add_key_value(ki)
    qualifying = template.create_qualifying_properties(
        signature, 'XadesObjects', 'xades')
    props = template.create_signed_properties(
        qualifying, name=signed_properties_id, datetime=sign_date)
    # Manually add DataObjectFormat
    data_obj = xmlsig.utils.create_node(
        'SignedDataObjectProperties', props, ns=constants.EtsiNS)
    obj_format = xmlsig.utils.create_node(
        'DataObjectFormat', data_obj, ns=constants.EtsiNS)
    obj_format.set('ObjectReference', '#' + reference_id)
    xmlsig.utils.create_node('MimeType', obj_format,
                             ns=constants.EtsiNS).text = 'text/xml'
    xmlsig.utils.create_node('Encoding', obj_format,
                             ns=constants.EtsiNS).text = 'UTF-8'
    return signature


class XAdESContext2(XAdESContext):

    def fill_x509_issuer_name(self, x509_issuer_serial):
        """
        Fills the X509IssuerSerial node
        :param x509_issuer_serial: X509IssuerSerial node
        :type x509_issuer_serial: lxml.etree.Element
        :return: None
        """
        x509_issuer_name = x509_issuer_serial.find(
            'ds:X509IssuerName', namespaces=NS_MAP)
        if x509_issuer_name is not None:
            x509_issuer_name.text = get_reversed_rdns_name(
                self.x509.issuer.rdns)
        x509_issuer_number = x509_issuer_serial.find(
            'ds:X509SerialNumber', namespaces=NS_MAP)
        if x509_issuer_number is not None:
            x509_issuer_number.text = str(self.x509.serial_number)

    def is_signed(self, node):
        """
        Check if document is already signed
        :param node: etree node
        :return: true if already signed
        """
        signed_value = node.find('ds:SignatureValue', namespaces=NS_MAP)
        return signed_value is not None and len(signed_value.text) > 0


class PolicyId2Exception(Exception):
    pass


SHA1 = xmlsig.constants.TransformSha1
SHA256 = xmlsig.constants.TransformSha256

# Signature policy in force: Anexo 2 of the v4.4 electronic receipts resolution (MH-DGT-RES-0027-2024).
# The identifier is the URL Hacienda serves the PDF from (note the hyphen in "xml-schemas"); its
# SHA-256 is the one published in Anexo 2 and matches the PDF downloaded on 2026-12-15.
POLICY_V44 = ('https://cdn.comprobanteselectronicos.go.cr/xml-schemas/Resoluci%C3%B3n_General_sobre_'
              'disposiciones_t%C3%A9cnicas_comprobantes_electr%C3%B3nicos_para_efectos_tributarios.pdf')
POLICY_V42 = ('https://www.hacienda.go.cr/ATV/ComprobanteElectronico/docs/esquemas/2016/v4.2/'
              'ResolucionComprobantesElectronicosDGT-R-48-2016_4.2.pdf')
POLICY_V4 = ('https://tribunet.hacienda.go.cr/docs/esquemas/2016/v4/'
             'Resolucion%20Comprobantes%20Electronicos%20%20DGT-R-48-2016.pdf')


class PolicyId2(PolicyId):
    check_strict = False
    # Digest of the signing certificate (CertDigest)
    hash_method = SHA1
    # Digest of each known policy document, by policy and algorithm. The first algorithm of a policy
    # is the one used to sign with it. The digests are fixed here, never downloaded while signing:
    # Hacienda's servers are not reliable enough to depend on them for every receipt.
    cache = {
        POLICY_V44: {
            SHA256: 'DWxin1xWOeI8OuWQXazh4VjLWAaCLAA954em7DMh0h8=',
        },
        POLICY_V42: {
            SHA1: 'E9/BBP0G1Z3JJQzOpwqpJuf7xdY=',
        },
        POLICY_V4: {
            # 'V8lVVNGDCPen6VELRD1Ja8HARFk=',
            SHA1: 'JyeDiicXk0QZL9hHKZW097BHnDo=',
        },
    }

    @property
    def policy_hash_method(self):
        """Algorithm of the SigPolicyHash when signing with this policy."""
        digests = self.cache.get(self.id)
        if not digests:
            raise PolicyId2Exception('Unknown signature policy: {}'.format(self.id))
        return next(iter(digests))

    def calculate_policy_node(self, node, sign=False):
        if not (sign or self.check_strict):
            return None
        if sign:
            remote = self.id
            hash_method = self.policy_hash_method
            policy_id = xmlsig.utils.create_node(
                'SignaturePolicyId', node, EtsiNS)
            identifier = xmlsig.utils.create_node(
                'SigPolicyId', policy_id, EtsiNS)
            xmlsig.utils.create_node(
                'Identifier', identifier, EtsiNS).text = self.id
            xmlsig.utils.create_node(
                'Description', identifier, EtsiNS).text = self.name
            digest = xmlsig.utils.create_node(
                'SigPolicyHash', policy_id, EtsiNS)
            digest_method = xmlsig.utils.create_node(
                'DigestMethod', digest, xmlsig.ns.DSigNs)
            digest_method.set('Algorithm', hash_method)
            digest_value = xmlsig.utils.create_node(
                'DigestValue', digest, xmlsig.ns.DSigNs)
            digest_value.text = self.cache[remote][hash_method]
            return policy_id
        policy_id = node.find('etsi:SignaturePolicyId', namespaces=NS_MAP)
        identifier = policy_id.find('etsi:SigPolicyId', namespaces=NS_MAP)
        remote = identifier.find('etsi:Identifier', namespaces=NS_MAP).text
        hash_method = policy_id.find(
            'etsi:SigPolicyHash/ds:DigestMethod', namespaces=NS_MAP).get('Algorithm')
        doc_digest_data = policy_id.find(
            'etsi:SigPolicyHash/ds:DigestValue', namespaces=NS_MAP).text
        digest_data = self.cache.get(remote, {}).get(hash_method)
        if digest_data is None:
            raise PolicyId2Exception('Unknown signature policy: {} ({})'.format(remote, hash_method))
        if doc_digest_data != digest_data:
            raise PolicyId2Exception('Wrong digest for the signature policy {}'.format(remote))
        return policy_id

    def calculate_certificate(self, node, key_x509):
        cert = xmlsig.utils.create_node('Cert', node, EtsiNS)
        cert_digest = xmlsig.utils.create_node('CertDigest', cert, EtsiNS)
        digest_algorithm = xmlsig.utils.create_node(
            'DigestMethod', cert_digest, xmlsig.constants.DSigNs)
        digest_algorithm.set('Algorithm', self.hash_method)
        digest_value = xmlsig.utils.create_node(
            'DigestValue', cert_digest, xmlsig.constants.DSigNs)
        digest_value.text = b64encode(
            key_x509.fingerprint(MAP_HASHLIB[self.hash_method]()))
        issuer_serial = xmlsig.utils.create_node('IssuerSerial', cert, EtsiNS)
        xmlsig.utils.create_node('X509IssuerName', issuer_serial,
                                 xmlsig.constants.DSigNs).text = get_reversed_rdns_name(key_x509.issuer.rdns)
        xmlsig.utils.create_node('X509SerialNumber', issuer_serial,
                                 xmlsig.constants.DSigNs).text = str(key_x509.serial_number)
        return
