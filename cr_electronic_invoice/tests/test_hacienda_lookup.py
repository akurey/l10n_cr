from unittest.mock import Mock, patch

import requests
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger

API = 'odoo.addons.cr_electronic_invoice.models.api_facturae'


@tagged('post_install', '-at_install')
class TestHaciendaLookup(TransactionCase):
    """The identification lookup every module shares: a JSON-friendly answer, or nothing."""

    def _lookup(self, **mocked):
        with patch(f'{API}.requests.get', **mocked) as get:
            return self.env['res.partner']._cr_hacienda_lookup('3101123456'), get

    def test_name_type_and_active_activities(self):
        answer = Mock(status_code=200)
        answer.json.return_value = {
            'nombre': ' COMPANY S.A. ', 'tipoIdentificacion': '02',
            'actividades': [{'codigo': '5610.0', 'descripcion': 'Restaurants', 'estado': 'A'},
                            {'codigo': '4711.0', 'descripcion': 'Closed', 'estado': 'I'}]}
        lookup, get = self._lookup(return_value=answer)
        self.assertEqual(lookup['name'], 'COMPANY S.A.')
        self.assertEqual(lookup['id_code'], '02')
        self.assertEqual(lookup['choices'], [['5610.0', 'Restaurants']])
        self.assertIn('identificacion=3101123456', get.call_args.args[0])
        self.assertEqual(get.call_args.kwargs['timeout'], 5)

    @mute_logger(API)
    def test_no_answer_is_none(self):
        for mocked in ({'side_effect': requests.exceptions.Timeout()},
                       {'return_value': Mock(status_code=404, reason='Not Found')}):
            with self.subTest(mocked=mocked):
                self.assertIsNone(self._lookup(**mocked)[0])
