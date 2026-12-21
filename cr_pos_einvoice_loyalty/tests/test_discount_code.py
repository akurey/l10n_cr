from odoo import Command
from odoo.addons.cr_pos_einvoice.tests.common import PosEinvoiceCommon
from odoo.exceptions import ValidationError
from odoo.tests import tagged


@tagged('post_install', '-at_install')
class TestPosDiscountCode(PosEinvoiceCommon):

    @classmethod
    @PosEinvoiceCommon.setup_country('cr')
    def setUpClass(cls):
        super().setUpClass()
        cls.program = cls.env['loyalty.program'].create({
            'name': "Promoción de prueba", 'program_type': 'promotion', 'trigger': 'auto',
            'rule_ids': [Command.create({})],
            'reward_ids': [Command.create({'discount': 10, 'discount_mode': 'percent'})]})
        cls.reward = cls.program.reward_ids
        cls.reward_product = cls.reward.discount_line_product_id

    def _order(self, qty, lines, refunded=None):
        """A paid and invoiced order of a product of 1000 and the line of a 10 % reward, as the till leaves it."""
        if not self.config.current_session_id:
            self.config.open_ui()
        values = []
        for product, price, extra in lines:
            total = price * qty
            values.append(Command.create({
                'product_id': product.id, 'qty': qty, 'price_unit': price,
                'tax_ids': [Command.set(self.product.taxes_id.ids)], 'price_subtotal_incl': total,
                'price_subtotal': self.company_data['company'].currency_id.round(total / 1.13), **extra}))
        total = sum(price for _product, price, _extra in lines) * qty
        order = self.env['pos.order'].create({
            'session_id': self.config.current_session_id.id, 'partner_id': self.walk_in.id, 'lines': values,
            'to_invoice': True, 'amount_total': total, 'amount_paid': 0, 'amount_return': 0,
            'amount_tax': total - total / 1.13})
        order.add_payment({'pos_order_id': order.id, 'amount': total, 'payment_method_id': self.cash.id})
        order.action_pos_order_paid()
        self._invoice_without_hacienda(order)
        return order

    def _sale(self):
        return self._order(1, [
            (self.product, 1000, {}),
            (self.reward_product, -100, {'reward_id': self.reward.id, 'is_reward_line': True})])

    def _discount(self, invoice, xsd_name):
        xml = self._signed_xml(invoice, xsd_name)
        return self._text(xml, 'CodigoDescuento'), float(self._text(xml, 'MontoDescuento'))

    def test_discount_of_a_program_goes_with_its_code(self):
        self.program.cr_discount_code_id = self.env.ref('cr_electronic_invoice.discount_code_6')
        sale = self._sale()
        code, amount = self._discount(sale.account_move, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(code, '06')
        self.assertAlmostEqual(amount, 100 / 1.13, places=2)
        # its return: the lines carry no reward of their own
        sold = sale.lines.sorted('price_unit', reverse=True)
        note = self._order(-1, [
            (self.product, 1000, {'refunded_orderline_id': sold[0].id}),
            (self.reward_product, -100, {'refunded_orderline_id': sold[1].id})])
        code, amount = self._discount(note.account_move, 'NotaCreditoElectronica_V4.4.xsd')
        self.assertEqual(code, '06')
        self.assertAlmostEqual(amount, 100 / 1.13, places=2)

    def test_program_without_code_is_a_commercial_discount(self):
        code, _amount = self._discount(self._sale().account_move, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(code, '07')

    def test_more_codes_than_a_line_takes_go_as_commercial(self):
        lines = [(self.product, 1000, {})]
        for number in (4, 5, 6, 8):
            program = self.program.copy({
                'cr_discount_code_id': self.env.ref('cr_electronic_invoice.discount_code_%d' % number).id})
            reward = program.reward_ids
            lines.append((reward.discount_line_product_id, -25, {'reward_id': reward.id, 'is_reward_line': True}))
        code, amount = self._discount(self._order(1, lines).account_move, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(code, '07')
        self.assertAlmostEqual(amount, 100 / 1.13, places=2)

    def test_a_code_that_needs_writing_is_refused(self):
        with self.assertRaises(ValidationError):
            self.program.cr_discount_code_id = self.env.ref('cr_electronic_invoice.discount_code_99')
