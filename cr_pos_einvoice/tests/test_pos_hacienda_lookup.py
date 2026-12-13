from unittest import SkipTest
from unittest.mock import patch

from odoo.addons.cr_electronic_invoice.models import api_facturae
from odoo.tests import Form, TransactionCase, new_test_user, tagged

ANSWER = {
    'status': 200, 'name': 'EMPRESA DE PRUEBA SOCIEDAD ANONIMA', 'id_type': '02',
    'activities': [{'estado': 'A', 'codigo': '999901', 'descripcion': 'Actividad de prueba', 'tipo': 'M'}],
}


@tagged('post_install', '-at_install')
class TestPosHaciendaLookup(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if 'number_electronic' in cls.env['pos.order']._fields:
            raise SkipTest("cr_electronic_invoice_pos numbers the sales of the point of sale")
        cls.env.company.write({'country_id': cls.env.ref('base.cr').id, 'frm_ws_ambiente': 'api-stag'})
        cls.cashier = new_test_user(cls.env, 'cr_pos_cashier',
                                    groups='base.group_user,point_of_sale.group_pos_user,base.group_partner_manager')

    def _form(self, **context):
        partners = self.env['res.partner'].with_user(self.cashier).with_context(**context)
        return Form(partners, view='base.view_partner_form')

    def _type_number(self, number, answer):
        with patch.object(api_facturae, 'get_economic_activities', return_value=answer) as lookup:
            form = self._form(cr_pos_lookup=True)
            form.name = 'Nombre digitado'
            form.vat = number
        return form, lookup

    def test_the_till_opens_the_customer_with_the_lookup(self):
        action = self.env.ref('point_of_sale.res_partner_action_edit_pos')
        self.assertIn('cr_pos_lookup', action.context)

    def test_name_type_and_activity_come_from_hacienda(self):
        form, _lookup = self._type_number('3-101-000098', ANSWER)
        partner = form.save()
        self.assertEqual(partner.name, ANSWER['name'])
        self.assertEqual(partner.vat, '3101000098')
        self.assertEqual(partner.identification_id.code, '02')
        self.assertEqual(partner.activity_id.code, '999901')

    def test_without_hacienda_the_customer_is_still_saved(self):
        form, _lookup = self._type_number('101110111', {'status': -1, 'text': 'timeout'})
        partner = form.save()
        self.assertEqual(partner.name, 'Nombre digitado')
        self.assertEqual(partner.identification_id.code, '01')
        self.assertFalse(partner.activity_id)

    def test_the_cashier_is_warned_without_hacienda(self):
        partner = self.env['res.partner'].with_context(cr_pos_lookup=True).new({'vat': '101110111'})
        with patch.object(api_facturae, 'get_economic_activities', return_value={'status': 500, 'text': 'down'}):
            self.assertIn('warning', partner._onchange_cr_pos_vat())

    def test_the_lookup_is_only_for_the_till(self):
        with patch.object(api_facturae, 'get_economic_activities') as lookup:
            form = self._form()
            form.name = 'Cliente'
            form.vat = '101110111'
        lookup.assert_not_called()

    def _without_hacienda(self, values, record=None):
        partners = self.env['res.partner'].with_context(cr_pos_lookup=True)
        partner = partners.new(values, origin=record)
        with patch.object(api_facturae, 'get_economic_activities', return_value={'status': -1, 'text': 'timeout'}):
            partner._onchange_cr_pos_vat()
        return partner

    def test_a_new_number_does_not_keep_the_activity_of_the_old_one(self):
        form, _lookup = self._type_number('3101000098', ANSWER)
        customer = form.save().sudo()
        changed = self._without_hacienda({'vat': '101110111', 'identification_id': customer.identification_id.id,
                                          'activity_id': customer.activity_id.id}, record=customer)
        self.assertFalse(changed.activity_id)
        self.assertEqual(changed.identification_id.code, '01')

    def test_the_type_is_not_guessed_when_the_number_leaves_doubt(self):
        self.assertFalse(self._without_hacienda({'vat': '12345678901'}).identification_id)

    def test_no_lookup_in_a_company_without_electronic_documents(self):
        self.env.company.country_id = self.env.ref('base.pa')
        with patch.object(api_facturae, 'get_economic_activities') as lookup:
            self.env['res.partner'].with_context(cr_pos_lookup=True).new({'vat': '101110111'})._onchange_cr_pos_vat()
        lookup.assert_not_called()
