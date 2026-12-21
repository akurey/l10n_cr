from unittest.mock import patch
from uuid import uuid4
from odoo import Command, fields
from odoo.addons.cr_electronic_invoice.models import api_facturae
from odoo.exceptions import UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import PosEinvoiceCommon


@tagged('post_install', '-at_install')
class TestPosEinvoice(PosEinvoiceCommon):

    def test_ticket_of_a_customer_without_identification(self):
        invoice = self._sell().account_move
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertEqual(len(invoice.number_electronic), 50)
        self.assertEqual(invoice.name, invoice.sequence)
        xml = self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(self._text(xml, 'Clave'), invoice.number_electronic)
        self.assertEqual(self._text(xml, 'TipoMedioPago'), '01')

    def test_invoice_of_an_identified_customer(self):
        sinpe = self.env.ref('cr_electronic_invoice.PaymentMethods_6')
        self.cash.cr_payment_method_id = sinpe
        invoice = self._sell(partner=self.customer).account_move
        self.assertEqual(invoice.tipo_documento, 'FE')
        xml = self._signed_xml(invoice, 'FacturaElectronica_V4.4.xsd')
        self.assertEqual(self._text(xml, 'TipoMedioPago'), sinpe.sequence)

    def test_an_invoice_confirmed_again_keeps_its_key(self):
        invoice = self._sell().account_move
        key = invoice.number_electronic
        # the point of sale lets nobody reset an invoice while its session is open
        self.config.current_session_id.action_pos_session_closing_control()
        invoice.button_draft()
        self.assertEqual(invoice.state, 'draft')
        invoice.action_post()
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.number_electronic, key, "Hacienda knows the sale by one key")

    def test_the_change_is_not_part_of_the_cash_received(self):
        # 1000 paid with 600 by card and 1000 in cash, 600 of change: the card received more
        order = self._sell(payments=[(self.card, 600), (self.cash, 1000), (self.cash, -600)])
        self.assertEqual(order.account_move.payment_methods_id, self.env.ref('cr_electronic_invoice.PaymentMethods_2'))

    def test_sale_on_account_is_not_reported_as_card(self):
        invoice = self._sell(partner=self.customer, payments=[(self.on_account, 1000)]).account_move
        self.assertEqual(invoice.payment_methods_id, self.env.ref('cr_electronic_invoice.PaymentMethods_4'))

    def test_refund_is_a_credit_note_of_the_ticket(self):
        sale = self._sell()
        note = self._sell(quantity=-1, refunded=sale).account_move
        self.assertEqual(note.tipo_documento, 'NC')
        xml = self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')
        referred = xml.xpath('//*[local-name()="InformacionReferencia"]/*[local-name()="Numero"]')
        self.assertEqual([node.text for node in referred], [sale.account_move.number_electronic])
        self.assertFalse(xml.xpath('//*[local-name()="Receptor"]'), "a ticket has no receiver, nor has its note")
        self.assertEqual(note.reference_code_id.code, '01', 'the whole ticket is given back')

    def test_part_of_a_ticket_given_back_corrects_it(self):
        sale = self._sell(quantity=2)
        note = self._sell(quantity=-1, refunded=sale).account_move
        self.assertEqual(note.reference_code_id.code, '02')
        xml = self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')
        self.assertFalse(xml.xpath('//*[local-name()="Receptor"]'))

    def test_electronic_invoicing_disabled(self):
        self.company_data['company'].frm_ws_ambiente = 'disabled'
        invoice = self._sell().account_move
        self.assertEqual(invoice.state, 'posted')
        self.assertFalse(invoice.number_electronic)

    def _sync(self, quantity=1, partner=False, refunded=None, to_invoice=False, method=None, reference=False,
              user=None, uid=None, date_order=None, orders=None):
        """A paid order as the till sends it, at once or when the signal comes back."""
        total = 1000 * quantity
        if not self.config.current_session_id:
            self.config.open_ui()
        line = {'product_id': self.product.id, 'qty': quantity, 'price_unit': 1000, 'price_subtotal_incl': total,
                'tax_ids': [Command.set(self.product.taxes_id.ids)],
                'price_subtotal': self.company_data['company'].currency_id.round(total / 1.13)}
        if refunded:
            line['refunded_orderline_id'] = refunded.lines.id
        uid = uid or str(uuid4())
        data = {
            'uuid': uid, 'name': uid, 'session_id': self.config.current_session_id.id, 'state': 'paid',
            'partner_id': partner and partner.id, 'to_invoice': to_invoice, 'date_order': date_order or fields.Datetime.now(),
            'amount_total': total, 'amount_paid': total, 'amount_return': 0,
            'amount_tax': total - line['price_subtotal'], 'lines': [Command.create(line)], **self._till_values(to_invoice),
            'payment_ids': [Command.create({'amount': total, 'payment_method_id': (method or self.cash).id,
                                            'payment_ref_no': reference or self._till_reference(method or self.cash)})]}
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            till = self.env['pos.order'] if orders is None else orders
            till.with_user(user or self.env.user).sync_from_ui([data])
        return self.env['pos.order'].search([('uuid', '=', uid)])

    def _sync_late(self, no_signal):
        """A sale charged two days ago on a phone that sends it now."""
        charged = fields.Datetime.subtract(fields.Datetime.now(), days=2)
        uid = str(uuid4())
        till = self.env['pos.order'].with_context(
            cr_phone_now=fields.Datetime.to_string(fields.Datetime.now()), cr_no_signal=[uid] if no_signal else [])
        return charged, self._sync(uid=uid, date_order=fields.Datetime.to_string(charged), orders=till)

    def test_a_sale_charged_without_signal_is_dated_when_it_was_charged(self):
        charged, order = self._sync_late(no_signal=True)
        self.assertTrue(order.cr_offline_sale)
        self.assertAlmostEqual((order.date_order - charged).total_seconds(), 0, delta=60)
        invoice = order.account_move
        self.assertEqual(invoice.cr_offline_sale_datetime, order.date_order)
        self.assertEqual(invoice.invoice_date,
                         fields.Datetime.context_timestamp(order.with_context(tz='America/Costa_Rica'),
                                                           order.date_order).date())
        self.assertEqual(invoice.number_electronic[41], '3', "situation: without internet")

    def test_a_late_sale_that_had_signal_stays_a_normal_one(self):
        _charged, order = self._sync_late(no_signal=False)
        self.assertFalse(order.cr_offline_sale)
        self.assertFalse(order.account_move.cr_offline_sale_datetime)
        self.assertEqual(order.account_move.number_electronic[41], '1')

    def _sinpe(self, name="SINPE de prueba"):
        method = self.env['pos.payment.method'].create(
            {'name': name, 'journal_id': self.company_data['default_journal_bank'].id,
             'cr_payment_method_id': self.env.ref('cr_electronic_invoice.PaymentMethods_6').id})
        self.config.current_session_id.action_pos_session_closing_control()
        self.config.payment_method_ids |= method
        return method

    def test_each_payment_method_reaches_the_document_with_its_code(self):
        sinpe = self._sinpe()
        for method, code in ((self.cash, '01'), (self.card, '02'), (self.on_account, '04'), (sinpe, '06')):
            order = self._sell(partner=self.customer, payments=[(method, 1000)])
            xml = self._signed_xml(order.account_move, 'FacturaElectronica_V4.4.xsd')
            self.assertEqual(self._text(xml, 'TipoMedioPago'), code, method.name)

    def _means_of_payment(self, xml):
        means = []
        for node in xml.xpath('//*[local-name()="MedioPago"]'):
            values = {child.tag.split('}')[1]: child.text for child in node}
            amount = values.get('TotalMedioPago')
            means.append((values['TipoMedioPago'], amount and float(amount)))
        return means

    def _means_of_sale(self, payments, quantity=1, **kwargs):
        order = self._sell(quantity, partner=self.customer, payments=payments, **kwargs)
        xml = self._signed_xml(order.account_move, 'FacturaElectronica_V4.4.xsd')
        means = self._means_of_payment(xml)
        if len(means) > 1:
            self.assertAlmostEqual(sum(amount for code, amount in means),
                                   float(self._text(xml, 'TotalComprobante')), 5)
        return means

    def test_a_sale_paid_with_two_means_reports_each_with_its_amount(self):
        means = self._means_of_sale([(self.cash, 400), (self.card, 600)])
        self.assertEqual(means, [('02', 600), ('01', 400)])

    def test_the_change_comes_out_of_the_cash(self):
        means = self._means_of_sale([(self.card, 700), (self.cash, 500), (self.cash, -200)])
        self.assertEqual(means, [('02', 700), ('01', 300)])

    def test_the_rounding_of_the_till_is_taken_from_the_cash(self):
        order = self._sell(partner=self.customer, payments=[(self.cash, 400), (self.card, 600)])
        self.assertEqual(order.account_move._cr_payment_method_totals(998), [('02', 600), ('01', 398)])

    def test_two_tills_methods_with_one_code_are_one_mean_of_payment(self):
        other_card = self.card.copy({'name': "Otra tarjeta de prueba"})
        self.config.payment_method_ids |= other_card
        self.assertEqual(self._means_of_sale([(self.card, 400), (other_card, 600)]), [('02', None)])

    def test_a_sale_partly_on_account_reports_one_mean_of_payment(self):
        self.assertEqual(self._means_of_sale([(self.cash, 400), (self.on_account, 600)]), [('01', None)])

    def test_the_vat_given_back_comes_out_of_the_card(self):
        means = self._means_of_sale([(self.cash, 400), (self.card, 600)], product=self.health)
        self.assertEqual([code for code, amount in means], ['02', '01'])
        self.assertEqual(dict(means)['01'], 400)
        self.assertLess(dict(means)['02'], 600)

    def test_more_means_than_the_document_takes_are_grouped_as_other(self):
        sinpe = self._sinpe()
        cheque, third_party = (self.card.copy({
            'name': name,
            'cr_payment_method_id': self.env.ref('cr_electronic_invoice.PaymentMethods_%s' % number).id,
        }) for name, number in (("Cheque de prueba", 3), ("Recaudado de prueba", 5)))
        self.config.current_session_id.action_pos_session_closing_control()
        self.config.payment_method_ids |= cheque | third_party
        means = self._means_of_sale([(self.cash, 100), (self.card, 400), (sinpe, 300), (cheque, 150),
                                     (third_party, 50)])
        self.assertEqual(means, [('02', 400), ('06', 300), ('03', 150), ('99', 150)])

    def test_a_sinpe_reference_pays_one_sale(self):
        # the messages are compared with their source text
        self.env = self.env(context=dict(self.env.context, lang='en_US'))
        sinpe = self._sinpe()
        self.assertTrue(sinpe.cr_unique_reference)
        self.assertFalse(self.card.cr_unique_reference)
        other = self._sinpe("Otro SINPE de prueba")
        first = self._sync(method=sinpe, reference='AB123')
        Payment = self.env['pos.payment']
        self.assertEqual(Payment.cr_reference_used(sinpe.id, ' ab123 '), first.display_name)
        self.assertEqual(Payment.cr_reference_used(other.id, 'AB123'), first.display_name)
        self.assertFalse(Payment.cr_reference_used(sinpe.id, 'AB%'))
        self.assertFalse(Payment.cr_reference_used(sinpe.id, 'AB123', first.uuid), "its own sale")
        # a sale the till already charged is kept, with a note for who reconciles
        repeated = self._sync(method=other, reference='ab123 ')
        self.assertEqual((repeated.payment_ids.payment_ref_no, repeated.account_move.state), ('ab123', 'posted'))
        self.assertIn('Check both payments', ''.join(repeated.message_ids.mapped('body')))
        # anywhere else the repeated reference is rejected
        with self.assertRaisesRegex(ValidationError, 'already paid'), self.env.cr.savepoint():
            repeated.payment_ids.write({'payment_ref_no': 'AB123'})
        self.assertEqual(self._sync(method=sinpe, reference='AB124').account_move.state, 'posted')

    def test_other_methods_may_repeat_a_reference(self):
        self._sync(method=self.card, reference='123456')
        self.assertEqual(self._sync(method=self.card, reference='123456').account_move.state, 'posted')
        self.assertFalse(self.env['pos.payment'].cr_reference_used(self.card.id, '123456'))

    def test_sale_without_customer_is_a_ticket_of_the_final_consumer(self):
        order = self._sync()
        consumer = self.env.ref('cr_pos_einvoice.partner_final_consumer')
        self.assertEqual(order.partner_id, consumer)
        self.assertFalse(order.to_invoice, "the till must not download a PDF for it")
        invoice = order.account_move
        self.assertEqual((invoice.state, invoice.tipo_documento, invoice.partner_id), ('posted', 'TE', consumer))
        self.assertEqual(len(invoice.number_electronic), 50)
        xml = self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(self._text(xml, 'Clave'), invoice.number_electronic)

    def test_customer_without_asking_for_invoice_gets_a_ticket(self):
        order = self._sync(partner=self.customer)
        self.assertEqual(order.partner_id, self.customer)
        self.assertEqual(order.account_move.tipo_documento, 'TE')
        self._signed_xml(order.account_move, 'TiqueteElectronico_V4.4.xsd')

    def test_export_customer_without_asking_for_invoice_gets_an_export_invoice(self):
        journal = self.company_data['default_journal_sale']
        journal.FEE_sequence_id = self.env['ir.sequence'].create(
            {'name': 'FEE', 'padding': 10, 'company_id': journal.company_id.id})
        buyer = self.env['res.partner'].create(
            {'name': "Turista", 'export': True, 'country_id': self.env.ref('base.es').id})
        order = self._sync(partner=buyer)
        self.assertEqual(order.account_move.tipo_documento, 'FEE')
        self._signed_xml(order.account_move, 'FacturaElectronicaExportacion_V4.4.xsd')

    def test_customer_asking_for_invoice(self):
        order = self._sync(partner=self.customer, to_invoice=True)
        self.assertTrue(order.to_invoice)
        self.assertEqual(order.account_move.tipo_documento, 'FE')
        self._signed_xml(order.account_move, 'FacturaElectronica_V4.4.xsd')

    def test_return_of_a_ticket_without_asking_for_invoice(self):
        sale = self._sync()
        note = self._sync(quantity=-1, partner=sale.partner_id, refunded=sale).account_move
        self.assertEqual(note.tipo_documento, 'NC')
        self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')

    def test_return_of_a_sale_without_document(self):
        sale = self._sell(to_invoice=False)
        self.assertFalse(self._sync(quantity=-1, partner=sale.partner_id, refunded=sale).account_move)

    def test_no_ticket_with_electronic_invoicing_disabled(self):
        self.company_data['company'].frm_ws_ambiente = 'disabled'
        order = self._sync()
        self.assertFalse(order.account_move)
        self.assertFalse(order.partner_id)

    def test_the_session_closes_with_its_tickets(self):
        self._sync()
        self._sync(partner=self.customer)
        session = self.config.current_session_id
        session.action_pos_session_closing_control()
        self.assertEqual(session.state, 'closed')

    def _moved(self):
        """Units of the product that left, once the session is closed."""
        session = self.config.current_session_id
        session.action_pos_session_closing_control()
        self.assertEqual(session.state, 'closed')
        return sum(self.env['stock.move'].search([('product_id', '=', self.product.id)]).mapped('product_uom_qty'))

    def test_the_stock_of_a_ticket_leaves_once(self):
        self.company_data['company'].anglo_saxon_accounting = True
        self.config.open_ui()
        self.config.current_session_id.update_stock_at_closing = True
        self._sync()
        self.assertEqual(self._moved(), 1)

    def test_a_document_that_cannot_be_made_does_not_hold_the_sale(self):
        legal_id = self.customer.vat
        self.customer.vat = '12345'
        order = self._sync(partner=self.customer)
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.account_move)
        self.assertTrue(order.cr_ticket_error)
        self.customer.vat = legal_id
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            order.action_pos_order_invoice()
        self.assertEqual(order.account_move.state, 'posted')
        self.assertFalse(order.cr_ticket_error)

    def test_return_and_sale_in_one_order_is_left_to_correct(self):
        sale = self._sync()
        total = 1000
        line = {'product_id': self.product.id, 'price_unit': 1000,
                'tax_ids': [Command.set(self.product.taxes_id.ids)]}
        net = self.company_data['company'].currency_id.round(total / 1.13)
        order = self.env['pos.order'].create({
            'session_id': self.config.current_session_id.id, 'amount_total': total, 'amount_paid': 0,
            'amount_return': 0, 'amount_tax': total - net, 'lines': [
                Command.create({**line, 'qty': -1, 'price_subtotal': -net, 'price_subtotal_incl': -total,
                                'refunded_orderline_id': sale.lines.id}),
                Command.create({**line, 'qty': 2, 'price_subtotal': 2 * net, 'price_subtotal_incl': 2 * total})]})
        order.add_payment({'pos_order_id': order.id, 'amount': total, 'payment_method_id': self.cash.id})
        order._process_saved_order(False)
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.account_move)
        self.assertTrue(order.cr_ticket_error)

    def test_the_final_consumer_stays_anonymous(self):
        consumer = self.env.ref('cr_pos_einvoice.partner_final_consumer')
        for values in ({'vat': '3101000098'}, {'email': 'x@example.com'}):
            with self.assertRaises(UserError):
                consumer.write(values)
        with self.assertRaises(UserError):
            consumer.unlink()

    def _notes(self, move):
        return ' '.join(str(body) for body in move.message_ids.mapped('body'))

    def test_card_sale_gives_back_the_reduced_vat(self):
        invoice = self._sell(product=self.health, payments=[(self.card, 1000)]).account_move
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertAlmostEqual(invoice.amount_total, 961.54, 2)
        self.assertAlmostEqual(sum(invoice.line_ids.mapped('balance')), 0)
        xml = self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        self.assertAlmostEqual(float(self._text(xml, 'TotalIVADevuelto')), 38.46, 2)
        self.assertAlmostEqual(float(self._text(xml, 'TotalComprobante')), 961.54, 2)
        # the till charged 1000: what was given back stays as the customer's credit, and the session still closes
        session = self.config.current_session_id
        session.action_pos_session_closing_control()
        self.assertEqual(session.state, 'closed')

    def test_refund_gives_back_the_same_amount_as_the_sale(self):
        sale = self._sell(product=self.health, payments=[(self.card, 1000)])
        # given back in cash: the note mirrors the document it reverses
        note = self._sell(quantity=-1, refunded=sale, product=self.health).account_move
        self.assertAlmostEqual(note.amount_total, sale.account_move.amount_total)
        self.assertEqual(note.reference_code_id, self.env.ref('cr_electronic_invoice.ReferenceCode_1'))
        self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')

    def _assert_not_electronic(self, note):
        self.assertEqual(note.state, 'posted')
        self.assertEqual(note.tipo_documento, 'disabled')
        self.assertFalse(note.number_electronic)
        self.assertIn('Hacienda', self._notes(note))
        note.generate_and_send_invoice()
        self.assertEqual(note.state_tributacion, 'na')

    def test_refund_of_a_sale_made_with_electronic_invoicing_disabled(self):
        company = self.company_data['company']
        company.frm_ws_ambiente = 'disabled'
        sale = self._sell()
        company.frm_ws_ambiente = 'api-stag'
        self._assert_not_electronic(self._sell(quantity=-1, refunded=sale).account_move)

    def test_invoiced_refund_of_a_sale_without_invoice(self):
        sale = self._sell(to_invoice=False)
        self._assert_not_electronic(self._sell(quantity=-1, refunded=sale).account_move)

    def test_customer_without_identification_type_gets_a_ticket(self):
        self.customer.identification_id = False
        sale = self._sell(partner=self.customer)
        invoice = sale.account_move
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertIn('identification', self._notes(invoice))
        self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        note = self._sell(quantity=-1, partner=self.customer, refunded=sale).account_move
        self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')

    def test_export_customer_gets_an_export_invoice(self):
        journal = self.company_data['default_journal_sale']
        journal.FEE_sequence_id = self.env['ir.sequence'].create(
            {'name': 'FEE', 'padding': 10, 'company_id': journal.company_id.id})
        buyer = self.env['res.partner'].create({
            'name': "Cliente del exterior", 'export': True, 'vat': 'ES12345678',
            'country_id': self.env.ref('base.es').id, 'email': 'export@example.com',
            'identification_id': self.env['identification.type'].search([('code', '=', '05')], limit=1).id})
        invoice = self._sell(partner=buyer).account_move
        self.assertEqual(invoice.tipo_documento, 'FEE')
        self._signed_xml(invoice, 'FacturaElectronicaExportacion_V4.4.xsd')

    def test_export_customer_without_tax_id(self):
        journal = self.company_data['default_journal_sale']
        journal.FEE_sequence_id = self.env['ir.sequence'].create(
            {'name': 'FEE', 'padding': 10, 'company_id': journal.company_id.id})
        buyer = self.env['res.partner'].create(
            {'name': "Turista", 'export': True, 'country_id': self.env.ref('base.es').id})
        invoice = self._sell(partner=buyer).account_move
        self.assertEqual(invoice.tipo_documento, 'FEE')
        self._signed_xml(invoice, 'FacturaElectronicaExportacion_V4.4.xsd')

    def test_rejected_ticket_of_a_customer_without_identification_type_is_replaced(self):
        self.customer.identification_id = False
        invoice = self._sell(partner=self.customer).account_move
        rejected_key = invoice.number_electronic
        invoice.state_tributacion = 'rechazado'
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.action_cr_einvoice_replace()
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertNotEqual(invoice.number_electronic, rejected_key)

    def test_invoice_address_gets_the_invoice_of_its_company(self):
        address = self.env['res.partner'].create(
            {'name': "Facturación", 'type': 'invoice', 'parent_id': self.customer.id})
        invoice = self._sell(partner=address).account_move
        self.assertEqual(invoice.partner_id, self.customer)
        self.assertEqual(invoice.tipo_documento, 'FE')

    def test_new_sale_of_an_exchange_keeps_its_own_means_of_payment(self):
        sale = self._sell(payments=[(self.cash, 1000)])
        card_method = self.card._cr_hacienda_payment_method()
        exchange = self._sell(quantity=2, payments=[(self.card, 2000)], to_invoice=False)
        exchange.lines.refunded_orderline_id = sale.lines
        self.assertEqual(exchange._prepare_invoice_vals()['payment_methods_id'], card_method.id)

    def test_return_without_the_original_sale_says_so(self):
        note = self._sell(quantity=-1).account_move
        self._assert_not_electronic(note)
        self.assertIn("not linked to the sale", self._notes(note))

    def test_journal_without_sequence_says_so(self):
        self.company_data['default_journal_sale'].TE_sequence_id = False
        invoice = self._sell().account_move
        self.assertEqual(invoice.state, 'posted')
        self.assertFalse(invoice.number_electronic)
        self.assertIn('sequence', self._notes(invoice))

    def test_an_asked_invoice_that_cannot_be_made_does_not_lose_the_sale(self):
        self.customer.vat = '12345'
        order = self._sync(partner=self.customer, to_invoice=True)
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.account_move)
        self.assertTrue(order.to_invoice)
        self.assertTrue(order.cr_ticket_error)
        self.assertTrue(order.picking_ids or order.session_id.update_stock_at_closing)

    def test_left_out_of_hacienda_and_posted_again(self):
        journal = self.company_data['default_journal_sale']
        ticket_sequence = journal.TE_sequence_id
        journal.TE_sequence_id = False
        invoice = self._sell().account_move
        self.assertEqual(invoice.tipo_documento, 'disabled')
        journal.TE_sequence_id = ticket_sequence
        invoice.button_draft()
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.action_post()
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.tipo_documento, 'TE')
        self.assertEqual(len(invoice.number_electronic), 50)

    def test_a_ticket_left_out_and_posted_again_stays_a_ticket(self):
        journal = self.company_data['default_journal_sale']
        ticket_sequence = journal.TE_sequence_id
        journal.TE_sequence_id = False
        invoice = self._sync(partner=self.customer).account_move
        self.assertEqual(invoice.tipo_documento, 'disabled')
        journal.TE_sequence_id = ticket_sequence
        invoice.button_draft()
        with patch.object(api_facturae, 'get_token_hacienda',
                          side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            invoice.action_post()
        self.assertEqual(invoice.tipo_documento, 'TE')

    def test_sale_on_account_is_a_credit_sale(self):
        self.assertFalse(self.customer.property_payment_term_id)
        invoice = self._sell(partner=self.customer, payments=[(self.on_account, 1000)]).account_move
        self.assertEqual(invoice.invoice_payment_term_id,
                         self.env.ref('cr_pos_einvoice.payment_term_on_account'))
        xml = self._signed_xml(invoice, 'FacturaElectronica_V4.4.xsd')
        self.assertEqual(self._text(xml, 'CondicionVenta'), '02')
        self.assertEqual(self._text(xml, 'PlazoCredito'), '8')

    def test_sale_on_account_keeps_the_credit_term_of_the_customer(self):
        term = self.env.ref('cr_pos_einvoice.payment_term_on_account').copy({'name': "Crédito de prueba"})
        term.line_ids.nb_days = 15
        self.customer.property_payment_term_id = term
        invoice = self._sell(partner=self.customer, payments=[(self.on_account, 1000)]).account_move
        self.assertEqual(invoice.invoice_payment_term_id, term)
        xml = self._signed_xml(invoice, 'FacturaElectronica_V4.4.xsd')
        self.assertEqual(self._text(xml, 'CondicionVenta'), '02')
        self.assertEqual(self._text(xml, 'PlazoCredito'), '15')

    def test_ticket_on_account_from_the_till_is_a_credit_sale(self):
        """The cashier asks for no invoice: the ticket states the sale condition and the term too."""
        invoice = self._sync(partner=self.customer, method=self.on_account).account_move
        xml = self._signed_xml(invoice, 'TiqueteElectronico_V4.4.xsd')
        self.assertEqual(self._text(xml, 'CondicionVenta'), '02')
        self.assertEqual(self._text(xml, 'PlazoCredito'), '8')

    def test_a_cashier_without_accounting_access_sells(self):
        """The catalogs of Hacienda are readable by accounting only: the till needs none of that."""
        cashier = new_test_user(
            self.env, 'cajero_de_prueba', groups='base.group_user,point_of_sale.group_pos_user',
            company_id=self.company_data['company'].id,
            company_ids=[Command.set(self.company_data['company'].ids)])
        term = self.env.ref('cr_pos_einvoice.payment_term_on_account').copy({'name': "Crédito de prueba"})
        term.line_ids.nb_days = 15
        self.customer.property_payment_term_id = term
        self.env.flush_all()
        self.env.invalidate_all()  # nothing the test user read is left for the cashier
        for to_invoice, xsd in ((False, 'TiqueteElectronico_V4.4.xsd'), (True, 'FacturaElectronica_V4.4.xsd')):
            order = self._sync(partner=self.customer, method=self.on_account, to_invoice=to_invoice, user=cashier)
            self.assertFalse(order.cr_ticket_error)
            xml = self._signed_xml(order.account_move, xsd)
            self.assertEqual(self._text(xml, 'CondicionVenta'), '02')
            self.assertEqual(self._text(xml, 'PlazoCredito'), '15')
        sale = self._sync(partner=self.customer, user=cashier)
        self.assertFalse(sale.cr_ticket_error)
        refund = self._sync(quantity=-1, partner=self.customer, refunded=sale, user=cashier)
        self.assertFalse(refund.cr_ticket_error)
        self.assertEqual(refund.account_move.tipo_documento, 'NC')

    def _payment_term(self, days):
        line = {'value': 'percent', 'value_amount': 100, 'nb_days': days}
        return self.env['account.payment.term'].create({
            'name': f"Plazo de prueba {days}", 'line_ids': [Command.clear(), Command.create(line)]})

    def test_sale_on_account_replaces_an_immediate_term_without_sale_condition(self):
        self.customer.property_payment_term_id = self._payment_term(0)
        invoice = self._sell(partner=self.customer, payments=[(self.on_account, 1000)]).account_move
        self.assertEqual(invoice.invoice_payment_term_id,
                         self.env.ref('cr_pos_einvoice.payment_term_on_account'))

    def test_sale_on_account_does_not_replace_a_term_without_sale_condition(self):
        term = self._payment_term(60)
        self.customer.property_payment_term_id = term
        order = self._sync(partner=self.customer, method=self.on_account)
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.account_move)
        self.assertIn(term.name, order.cr_ticket_error)

    def test_a_cash_sale_has_no_credit_term(self):
        invoice = self._sell(partner=self.customer).account_move
        self.assertFalse(invoice.invoice_payment_term_id)

    def test_means_of_payment_without_a_hacienda_method(self):
        transfer = self.env.ref('cr_electronic_invoice.PaymentMethods_4')
        self.card.cr_payment_method_id = False
        self.assertEqual(self.card._cr_hacienda_payment_method(), transfer)
        self.assertEqual(self.cash._cr_hacienda_payment_method(),
                         self.env.ref('cr_electronic_invoice.PaymentMethods_1'))
