from unittest.mock import patch

from odoo.addons.point_of_sale.models.pos_order import PosOrder
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestStandardTill(TransactionCase):
    """A sale on a till of the standard point of sale: it is created, it gets its sequences and its key, and the
    VAT of the standard chart of accounts has the codes the XML needs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.vat = '3101000000'
        cls.config = cls.env['pos.config'].create({'name': 'Caja estandar prueba'})
        cls.session = cls.env['pos.session'].create({'config_id': cls.config.id, 'user_id': cls.env.uid})

    def _order(self, **vals):
        return self.env['pos.order'].create({
            'session_id': self.session.id, 'company_id': self.company.id,
            'amount_tax': 0, 'amount_total': 0, 'amount_paid': 0, 'amount_return': 0, **vals})

    def test_orders_are_created_in_a_list(self):
        """Odoo 19 creates many orders at once: create receives a list."""
        orders = self.env['pos.order'].create([
            {'session_id': self.session.id, 'company_id': self.company.id, 'amount_tax': 0, 'amount_total': 0,
             'amount_paid': 0, 'amount_return': 0} for _i in range(2)])
        self.assertEqual(len(orders), 2)

    def test_a_new_till_gets_its_sequences_once(self):
        self.config.create_sequences()
        first = (self.config.FE_sequence_id, self.config.NC_sequence_id, self.config.TE_sequence_id)
        self.assertTrue(all(first))
        self.config.create_sequences()
        self.assertEqual(first, (self.config.FE_sequence_id, self.config.NC_sequence_id, self.config.TE_sequence_id),
                         'the sequences that exist are kept, not replaced')

    def test_a_sale_gets_a_ticket_key_without_customer_and_an_invoice_key_with_one(self):
        self.config.TE_sequence_id = self.config.FE_sequence_id = self.config.NC_sequence_id = False
        customer = self.env['res.partner'].create({'name': 'Cliente con cedula prueba', 'vat': '3101999999'})
        with patch.object(PosOrder, 'action_pos_order_paid', return_value=True):
            ticket = self._order()
            ticket.action_pos_order_paid()
            invoice = self._order(partner_id=customer.id)
            invoice.action_pos_order_paid()
        self.assertEqual(ticket.tipo_documento, 'TE')
        self.assertEqual(len(ticket.number_electronic), 50)
        self.assertEqual(ticket.number_electronic[29:31], '04', 'the code of the ticket in the key')
        self.assertEqual(invoice.tipo_documento, 'FE')
        self.assertEqual(len(invoice.number_electronic), 50)
        self.assertEqual(invoice.number_electronic[29:31], '01')
        self.assertNotEqual(ticket.number_electronic, invoice.number_electronic)

    def test_a_sale_with_a_key_from_the_screen_keeps_it(self):
        key = '5' * 50
        with patch.object(PosOrder, 'action_pos_order_paid', return_value=True):
            order = self._order(number_electronic=key, tipo_documento='TE')
            order.action_pos_order_paid()
        self.assertEqual(order.number_electronic, key)

    def test_a_company_without_identification_is_told(self):
        config = self.env['pos.config'].create({'name': 'Caja sin cedula prueba'})
        self.company.vat = False
        with self.assertRaises(UserError):
            config.create_sequences()

    def test_the_xml_is_built_with_the_functions_that_exist(self):
        """The POS called a builder that does not exist and a base64 function removed from Python."""
        from odoo.addons.cr_electronic_invoice.models import api_facturae
        self.assertTrue(hasattr(api_facturae, 'gen_xml_v4_4'))
        from odoo.addons.cr_electronic_invoice_pos.models import electronic_invoice
        path = electronic_invoice.__file__
        with open(path) as source:
            code = source.read()
        self.assertNotIn('gen_xml_v43', code)
        self.assertNotIn('encodestring', code)
