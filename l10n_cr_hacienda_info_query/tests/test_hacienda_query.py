import json
from unittest.mock import patch

import requests
from odoo.tests import TransactionCase, tagged


class Answer:
    status_code = 200

    def __init__(self, content):
        self._content = json.dumps(content).encode()


@tagged('post_install', '-at_install')
class TestHaciendaQuery(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        set_param = cls.env['ir.config_parameter'].sudo().set_param
        set_param('url_base', 'https://hacienda.example.com/ae?')
        set_param('url_base_yo_contribuyo', False)

    def _typed(self, number, content=None, error=None, **context):
        partner = self.env['res.partner'].with_context(**context).new({'vat': number})
        with patch.object(requests, 'get', return_value=Answer(content or {}), side_effect=error) as get:
            partner.onchange_vat()
        return partner, get

    def test_the_number_keeps_only_what_identifies(self):
        partners = self.env['res.partner']
        self.assertEqual(partners.limpiar_cedula('3-101-000098'), '3101000098')
        self.assertEqual(partners.limpiar_cedula('3-101-a00001'), '3101A00001')
        self.assertFalse(partners.limpiar_cedula(False))

    def test_the_name_comes_from_hacienda(self):
        partner, get = self._typed('3101000098', {'nombre': 'EMPRESA DE PRUEBA', 'tipoIdentificacion': '02'})
        self.assertEqual(partner.name, 'EMPRESA DE PRUEBA')
        self.assertIn('identificacion=3101000098', get.call_args.args[0])
        self.assertFalse(partner.hacienda_query_warning)

    def test_an_unavailable_service_warns(self):
        partner, _get = self._typed('3101000098', error=requests.exceptions.Timeout)
        self.assertTrue(partner.hacienda_query_warning)

    def test_the_context_of_the_till_alone_does_not_turn_it_off(self):
        # only a till that does its own lookup turns this one off: cr_pos_einvoice, for a company that issues
        company = self.env.company
        company.country_id = self.env.ref('base.us')
        _partner, get = self._typed('3101000098', {'nombre': 'X'}, cr_pos_lookup=True)
        self.assertTrue(get.called)
