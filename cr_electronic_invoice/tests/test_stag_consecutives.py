from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae

CEDULA = '3101123456'
OTHER = '3101654321'


def clave(consecutivo, cedula=CEDULA):
    """A 50-digit key: country, date, issuer (12), consecutive (20), situation and security code."""
    return '506' + '231226' + cedula.zfill(12) + consecutivo + '1' + '12345678'


class FakeResponse:
    def __init__(self, payload, total, status_code=206, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = {'Content-Range': f'0-50/{total}', **(headers or {})}

    def json(self):
        return self._payload


@tagged('post_install', '-at_install')
class TestStagConsecutives(TransactionCase):
    """The company button that moves the electronic document sequences of a test database past the numbers
    Hacienda's test environment already holds, so its documents are not rejected as duplicates."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.write({
            'vat': CEDULA, 'frm_ws_ambiente': 'api-stag', 'sucursal_MR': 1, 'terminal_MR': 1,
            'identification_id': cls.env.ref('cr_electronic_invoice.Identificationtype_02').id,
        })
        Sequence = cls.env['ir.sequence']
        cls.fe, cls.nc, cls.te, cls.fec = (
            Sequence.create({'name': name, 'padding': 10, 'number_next': 5}) for name in ('FE', 'NC', 'TE', 'FEC'))
        cls.company.FEC_sequence_id = cls.fec
        cls.journal = cls.env['account.journal'].create({
            'name': 'Ventas stag', 'type': 'sale', 'code': 'TSTG', 'sucursal': 1, 'terminal': 1,
            'FE_sequence_id': cls.fe.id, 'NC_sequence_id': cls.nc.id, 'TE_sequence_id': cls.te.id,
        })

    def _sync(self, pages):
        """Runs the button with Hacienda answering the given pages (a list of FakeResponse)."""
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae.requests, 'get', side_effect=pages) as get:
            result = self.company.action_sync_stag_consecutives()
        # number_next_actual is computed without dependencies: read it again from the database sequence
        self.env.invalidate_all()
        return result, get

    def test_moves_each_sequence_past_hacienda(self):
        page = [
            {'clave': clave('00100001010000000240'), 'notasCredito': [{'clave': clave('00100001030000000031')}]},
            {'clave': clave('00100001010000000396'), 'notasCredito': []},
            # another branch: not what this journal numbers under
            {'clave': clave('00200001010000009999')},
            # FEC: the company sequence takes every branch
            {'clave': clave('00200002080000000700')},
        ]
        result, get = self._sync([FakeResponse(page, 4)])
        self.assertEqual(get.call_args.kwargs['params']['emisor'], '02' + CEDULA.zfill(12))
        self.assertEqual(self.fe.number_next_actual, 397)
        self.assertEqual(self.nc.number_next_actual, 32)
        self.assertEqual(self.te.number_next_actual, 5, 'Hacienda holds no ticket: the sequence stays')
        self.assertEqual(self.fec.number_next_actual, 701)
        self.assertEqual(result['params']['type'], 'success')
        self.assertIn('397', self.company.message_ids[0].body)

    def test_reads_every_page(self):
        first = [{'clave': clave(f'00100001010000000{n:03d}')} for n in range(1, 51)]
        second = [{'clave': clave('00100001010000000800')}]
        _result, get = self._sync([FakeResponse(first, 51), FakeResponse(second, 51)])
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args.kwargs['params']['offset'], 50)
        self.assertEqual(self.fe.number_next_actual, 801)

    def test_never_moves_a_sequence_back(self):
        self.fe.number_next = 1000
        self._sync([FakeResponse([{'clave': clave('00100001010000000396')}], 1)])
        self.assertEqual(self.fe.number_next_actual, 1000)

    def test_ignores_other_issuers(self):
        self._sync([FakeResponse([{'clave': clave('00100001010000000396', OTHER)}], 1)])
        self.assertEqual(self.fe.number_next_actual, 5)

    def test_hacienda_refusal_is_readable(self):
        refused = FakeResponse([], 0, status_code=403,
                               headers={'X-Error-Cause': 'No esta autorizado para ver los documentos de este emisor'})
        with self.assertRaisesRegex(UserError, 'No esta autorizado'):
            self._sync([refused])
        self.assertEqual(self.fe.number_next_actual, 5)

    def test_only_in_the_test_environment(self):
        self.company.frm_ws_ambiente = 'api-prod'
        with self.assertRaises(UserError), patch.object(api_facturae.requests, 'get') as get:
            self.company.action_sync_stag_consecutives()
        get.assert_not_called()

    def test_only_administrators(self):
        user = self.env['res.users'].create({
            'name': 'Facturador', 'login': 'facturador_stag',
            'group_ids': [(6, 0, [self.env.ref('account.group_account_invoice').id])],
        })
        with self.assertRaises(AccessError):
            self.company.with_user(user).action_sync_stag_consecutives()
