from unittest.mock import patch

from odoo.addons.cr_electronic_invoice.models import api_facturae
from odoo.tests import tagged

from .common import CrPosCase


class FakeResponse:
    status_code = 206

    def __init__(self, claves):
        self._payload = [{'clave': clave} for clave in claves]
        self.headers = {'Content-Range': f'0-50/{len(claves)}'}

    def json(self):
        return self._payload


@tagged('post_install', '-at_install')
class TestStagConsecutivesTill(CrPosCase):
    """The company button that syncs the test numbering with Hacienda also moves each till's sequences,
    under the till's own branch and terminal."""

    def test_moves_the_till_sequences(self):
        self.config.write({'sucursal': 3, 'terminal': 2})
        self.config.create_sequences()
        cedula = self.company_data['company'].vat.zfill(12)
        claves = [
            '506231226' + cedula + '00300002040000000300' + '112345678',  # this till's ticket
            '506231226' + cedula + '00100001040000009000' + '112345678',  # another branch
        ]
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae.requests, 'get', return_value=FakeResponse(claves)):
            self.company_data['company'].action_sync_stag_consecutives()
        self.env.invalidate_all()
        self.assertEqual(self.config.TE_sequence_id.number_next_actual, 301)
        self.assertEqual(self.config.FE_sequence_id.number_next_actual, 1)
