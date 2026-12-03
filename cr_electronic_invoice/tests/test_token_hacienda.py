import base64
import datetime
from unittest.mock import patch

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

from ..models import api_facturae


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError('not JSON')
        return self._payload


@tagged('post_install', '-at_install')
class TestTokenHacienda(TransactionCase):
    """Hacienda rejecting the token request (for instance a test user against the production
    realm) gives a readable error instead of an UnboundLocalError."""

    def setUp(self):
        super().setUp()
        # Module-level cache, keyed by (company, environment, credentials): clear every one
        # of the parallel dicts so a cached token from another test can't leak in here.
        api_facturae.last_tokens.clear()
        api_facturae.last_tokens_time.clear()
        api_facturae.last_tokens_expire.clear()
        api_facturae.last_tokens_refresh.clear()
        # A database whose company has no sales journal yet cannot even build a new invoice.
        self.env['account.journal'].create({'name': 'Ventas token', 'type': 'sale', 'code': 'TTKN'})
        self.invoice = self.env['account.move'].new({'move_type': 'out_invoice'})

    def _token(self, response):
        with patch.object(api_facturae.requests, 'request', return_value=response):
            return api_facturae.get_token_hacienda(self.invoice, 'api-prod')

    def test_token_ok(self):
        token = self._token(FakeResponse(200, {'access_token': 'abc', 'expires_in': 300,
                                               'refresh_expires_in': 600}))
        self.assertEqual(token, 'abc')

    def test_token_is_cached(self):
        """Regression test: the freshly fetched token must be cached (not the stale value that
        was in `last_tokens` before the call), otherwise every call re-authenticates against
        Hacienda's IdP instead of reusing the token for its ~5 minute validity window."""
        response = FakeResponse(200, {'access_token': 'abc', 'expires_in': 300,
                                      'refresh_expires_in': 600})
        with patch.object(api_facturae.requests, 'request', return_value=response) as mock_request:
            first = api_facturae.get_token_hacienda(self.invoice, 'api-prod')
            second = api_facturae.get_token_hacienda(self.invoice, 'api-prod')
        self.assertEqual(first, 'abc')
        self.assertEqual(second, 'abc')
        mock_request.assert_called_once()

    def test_token_is_not_reused_across_environments(self):
        """Regression test: switching the company's Hacienda environment (staging <-> production)
        must not reuse a token cached for the other environment, otherwise a user who just
        switched to Producción (or just fixed their credentials) could see "Conexión correcta"
        and have documents sent to the production endpoint using what is actually a stale
        staging token (or vice versa)."""
        response = FakeResponse(200, {'access_token': 'abc', 'expires_in': 300,
                                      'refresh_expires_in': 600})
        with patch.object(api_facturae.requests, 'request', return_value=response) as mock_request:
            first = api_facturae.get_token_hacienda(self.invoice, 'api-prod')
            second = api_facturae.get_token_hacienda(self.invoice, 'api-stag')
        self.assertEqual(first, 'abc')
        self.assertEqual(second, 'abc')
        self.assertEqual(mock_request.call_count, 2)

    def test_token_is_not_reused_across_credentials(self):
        """Same regression as above, but for the case the user corrects a wrong username/password
        under the same environment: the old token (obtained with the old credentials) must not
        be reused."""
        response = FakeResponse(200, {'access_token': 'abc', 'expires_in': 300,
                                      'refresh_expires_in': 600})
        with patch.object(api_facturae.requests, 'request', return_value=response) as mock_request:
            first = api_facturae.get_token_hacienda(self.invoice, 'api-prod')
            self.invoice.company_id.frm_ws_identificador = 'otro-usuario@stag.comprobanteselectronicos.go.cr'
            second = api_facturae.get_token_hacienda(self.invoice, 'api-prod')
        self.assertEqual(first, 'abc')
        self.assertEqual(second, 'abc')
        self.assertEqual(mock_request.call_count, 2)

    def test_missing_expires_in_does_not_crash_next_call(self):
        """Regression test: an IdP answer missing `expires_in` must not cache None as the
        expiry, otherwise the next call's freshness check (`token_expire - 10`) raises
        TypeError instead of simply treating the token as not fresh."""
        response = FakeResponse(200, {'access_token': 'abc'})
        with patch.object(api_facturae.requests, 'request', return_value=response) as mock_request:
            first = api_facturae.get_token_hacienda(self.invoice, 'api-prod')
            second = api_facturae.get_token_hacienda(self.invoice, 'api-prod')
        self.assertEqual(first, 'abc')
        self.assertEqual(second, 'abc')
        # No cached expiry ever looks fresh, so the IdP is hit again.
        self.assertEqual(mock_request.call_count, 2)

    @mute_logger('odoo.addons.cr_electronic_invoice.models.api_facturae')  # "token_hacienda failed", on purpose
    def test_rejected_credentials(self):
        with self.assertRaisesRegex(UserError, r'HTTP 401: Invalid user credentials.*ambiente Pruebas'):
            self._token(FakeResponse(401, {'error': 'invalid_grant',
                                           'error_description': 'Invalid user credentials'}))

    @mute_logger('odoo.addons.cr_electronic_invoice.models.api_facturae')  # "token_hacienda failed", on purpose
    def test_rejected_with_a_non_json_answer(self):
        with self.assertRaisesRegex(UserError, r'HTTP 400: -'):
            self._token(FakeResponse(400, None))

    def test_server_error_is_transient(self):
        with self.assertRaisesRegex(api_facturae.HaciendaUnavailable, r'HTTP 503'):
            self._token(FakeResponse(503, None))

    def test_button_logs_environment_and_expiration(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Llave de prueba')])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=30))
                .sign(key, hashes.SHA256()))
        company = self.env.company
        company.write({
            'frm_ws_ambiente': 'api-stag', 'frm_pin': '1234',
            'signature': base64.b64encode(pkcs12.serialize_key_and_certificates(
                b'prueba', key, cert, None, serialization.BestAvailableEncryption(b'1234'))),
        })
        response = FakeResponse(200, {'access_token': 'abc', 'expires_in': 300, 'refresh_expires_in': 600})
        with patch.object(api_facturae.requests, 'request', return_value=response):
            company.test_get_token()
        body = company.message_ids[:1].body
        self.assertIn('Conexión correcta con Hacienda (Pruebas)', body)
        self.assertIn('La llave criptográfica vence el', body)

    def test_get_token_tests_this_company_not_the_users_active_one(self):
        """T04294: 'Probar conexión' on company B's form must test B's OWN Hacienda
        credentials, even when the current user's active/default company is a different
        one (A) - e.g. an admin managing several client companies from one login."""
        company_a = self.env['res.company'].create({
            'name': 'Company A - T04294',
            'frm_ws_identificador': 'user-a', 'frm_ws_password': 'password-a',
        })
        company_b = self.env['res.company'].create({
            'name': 'Company B - T04294', 'frm_ws_ambiente': 'api-stag',
            'frm_ws_identificador': 'user-b', 'frm_ws_password': 'password-b',
        })
        # The current user's active/default company is A, not B.
        self.env.user.write({
            'company_ids': [(4, company_a.id), (4, company_b.id)],
            'company_id': company_a.id,
        })
        api_facturae.last_tokens.pop(company_b.id, None)
        response = FakeResponse(200, {'access_token': 'abc', 'expires_in': 300, 'refresh_expires_in': 600})
        with patch.object(api_facturae.requests, 'request', return_value=response) as mock_request:
            company_b.test_get_token()
        sent_data = mock_request.call_args.kwargs['data']
        self.assertEqual(sent_data['username'], 'user-b',
                         "Tested company A's credentials instead of company B's")
        self.assertEqual(sent_data['password'], 'password-b')

    def test_connection_error(self):
        with patch.object(api_facturae.requests, 'request', side_effect=requests.exceptions.ConnectionError('down')):
            with self.assertRaisesRegex(api_facturae.HaciendaUnavailable, 'could not be reached'):
                api_facturae.get_token_hacienda(self.invoice, 'api-prod')
