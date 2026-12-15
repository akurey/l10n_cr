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
        cls.company.write({'country_id': cls.env.ref('base.cr').id, 'vat': '3101000000',
                           'frm_ws_ambiente': 'api-stag'})
        cls.config = cls.env['pos.config'].create({'name': 'Caja estandar prueba'})
        cls.session = cls.env['pos.session'].create({'config_id': cls.config.id, 'user_id': cls.env.uid})

    @staticmethod
    def _paid(orders):
        """The stand-in of Odoo's own action_pos_order_paid: the order ends up paid."""
        orders.write({'state': 'paid'})
        return True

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
        with patch.object(PosOrder, 'action_pos_order_paid', autospec=True, side_effect=self._paid):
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

    def test_an_order_that_is_not_paid_takes_no_consecutive(self):
        """The key is given once the order is paid: a payment that fails leaves no gap in the consecutive."""
        self.config.create_sequences()
        before = self.config.TE_sequence_id.number_next_actual
        with patch.object(PosOrder, 'action_pos_order_paid', autospec=True, return_value=True):
            order = self._order()
            order.action_pos_order_paid()
        self.assertFalse(order.number_electronic)
        self.assertEqual(self.config.TE_sequence_id.number_next_actual, before)

    def test_a_sale_with_a_key_from_the_screen_keeps_it(self):
        key = '5' * 50
        with patch.object(PosOrder, 'action_pos_order_paid', autospec=True, side_effect=self._paid):
            order = self._order(number_electronic=key, tipo_documento='TE')
            order.action_pos_order_paid()
        self.assertEqual(order.number_electronic, key)

    def test_a_company_without_identification_is_told(self):
        config = self.env['pos.config'].create({'name': 'Caja sin cedula prueba'})
        self.company.vat = False
        with self.assertRaises(UserError):
            config.create_sequences()

    def test_a_company_without_electronic_invoicing_sells_without_key_nor_identification(self):
        self.company.write({'vat': False, 'frm_ws_ambiente': 'disabled'})
        config = self.config
        config.TE_sequence_id = config.FE_sequence_id = config.NC_sequence_id = False
        with patch.object(PosOrder, 'action_pos_order_paid', autospec=True, side_effect=self._paid):
            sale = self._order()
            sale.action_pos_order_paid()
            # two returns: the placeholder of the first one must not collide with the second one's
            first = self._order(pos_order_id=sale.id)
            first.action_pos_order_paid()
            first.flush_recordset()  # the next one comes in another request
            second = self._order(pos_order_id=sale.id)
            second.action_pos_order_paid()
        self.assertEqual(sale.state, 'paid')
        self.assertFalse(sale.number_electronic)
        self.assertFalse(first.number_electronic or second.number_electronic)
        self.assertFalse(config.TE_sequence_id or config.FE_sequence_id or config.NC_sequence_id)

    def test_a_company_of_another_country_takes_no_key(self):
        self.company.country_id = self.env.ref('base.pa')
        with patch.object(PosOrder, 'action_pos_order_paid', autospec=True, side_effect=self._paid):
            order = self._order()
            order.action_pos_order_paid()
        self.assertFalse(order.number_electronic)

    def test_a_return_of_the_standard_till_takes_no_consecutive(self):
        self.config.create_sequences()
        before = self.config.TE_sequence_id.number_next_actual
        with patch.object(PosOrder, 'action_pos_order_paid', autospec=True, side_effect=self._paid):
            order = self._order(amount_total=-1000, amount_paid=-1000)
            order.action_pos_order_paid()
        self.assertFalse(order.number_electronic)
        self.assertEqual(self.config.TE_sequence_id.number_next_actual, before)

    def test_the_xml_builder_the_till_calls_exists(self):
        """The POS called a builder that does not exist."""
        from odoo.addons.cr_electronic_invoice.models import api_facturae
        self.assertTrue(callable(api_facturae.gen_xml_v4_4))

    def test_MIG_151_hacienda_answer_without_state_keeps_the_order_and_a_part_of_a_state_is_not_the_state(self):
        """The check of the paid orders: an answer with no "ind-estado" does not fail the run, and "firma" is
        not "firma_invalida"."""
        from odoo.addons.cr_electronic_invoice.models import api_facturae
        key = '50626112600310112345600400001010000000007100000007'
        order = self._order(state='paid', number_electronic=key, state_tributacion='procesando')
        other = self._order(state='paid', number_electronic=key[:30] + '8' + key[31:],
                           state_tributacion='procesando')
        # (create() gives a new key to an order whose consecutive, characters 21 to 41, is already taken)
        self.assertEqual(len(other.number_electronic), 50)
        orders = order | other
        # the check looks at every order waiting in the database: only these two stay waiting (the test
        # transaction is rolled back), so rows that are not the test's cannot change what it measures
        self.env['pos.order'].search([('id', 'not in', orders.ids),
                                      ('state_tributacion', 'in', ('recibido', 'procesando'))]
                                     ).write({'state_tributacion': 'error'})
        # the run commits its progress, which a test cannot do
        commit = patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=float('inf'))
        with commit, patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', return_value={'status': 200}):
            self.env['pos.order']._consultahacienda_pos(max_orders=10 ** 6)
        self.assertEqual(orders.mapped('state_tributacion'), ['procesando', 'procesando'])
        self.assertEqual(orders.mapped('error_count'), [0, 0])
        with commit, patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', return_value={'status': 200, 'ind-estado': 'firma_invalida'}):
            self.env['pos.order']._consultahacienda_pos(max_orders=10 ** 6)
        self.assertEqual(orders.mapped('error_count'), [1, 1])
        self.assertEqual(orders.mapped('state_tributacion'), ['procesando', 'procesando'])
