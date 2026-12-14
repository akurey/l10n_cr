import re
from datetime import timedelta
from unittest.mock import patch

from freezegun import freeze_time

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.cr_pos_einvoice.tests.common import PosEinvoiceCommon
from odoo.addons.cr_pos_einvoice.tests import test_pos_einvoice


class TicketInvoiceCommon(PosEinvoiceCommon):

    def _ticket(self, **kwargs):
        """A sale whose electronic ticket Hacienda accepted."""
        order = self._sell(**kwargs)
        self.assertEqual(order.account_move.tipo_documento, 'TE')
        order.account_move.state_tributacion = 'aceptado'
        return order

    def _assert_settled(self, ticket, invoice):
        note = ticket.reversal_move_ids
        self.assertEqual((note.move_type, note.tipo_documento, note.state), ('out_refund', 'NC', 'posted'))
        self.assertEqual(note.amount_total, ticket.amount_total)
        self.assertEqual(invoice.amount_total, ticket.amount_total)
        for move in ticket | note:
            self.assertTrue(move.currency_id.is_zero(move.amount_residual), move.name)
        self.assertIn(invoice.payment_state, ('paid', 'in_payment'))


@tagged('post_install', '-at_install', 'post_install_l10n')
class TestTicketInvoice(TicketInvoiceCommon):

    def test_credit_note_and_invoice(self):
        order = self._ticket(quantity=2)
        ticket = order.account_move

        invoice = order._cr_invoice_ticket(self.customer)

        self.assertEqual((invoice.move_type, invoice.tipo_documento, invoice.state), ('out_invoice', 'FE', 'posted'))
        self.assertEqual(invoice.partner_id, self.customer)
        self.assertEqual(order.account_move, invoice)
        self.assertEqual(order.partner_id, self.customer)
        self._assert_settled(ticket, invoice)
        # nobody is left owing or owed: neither the final consumer of the ticket nor the customer
        lines = self.env['account.move.line'].search([
            ('partner_id', 'in', (ticket.partner_id | self.customer).ids),
            ('account_type', '=', 'asset_receivable'), ('parent_state', '=', 'posted')])
        for partner, partner_lines in lines.grouped('partner_id').items():
            self.assertFalse(sum(partner_lines.mapped('balance')), partner.name)

        note = ticket.reversal_move_ids
        xml = self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd')
        reference = xml.xpath('//*[local-name()="InformacionReferencia"]')[0]
        self.assertEqual(self._text(reference, 'TipoDocIR'), '04')
        self.assertEqual(self._text(reference, 'Codigo'), '01')
        # _text searches the whole document: the number is read inside its block
        self.assertEqual(reference.findtext('{*}Numero'), ticket.number_electronic)
        xml = self._signed_xml(invoice, 'FacturaElectronica_V4.4.xsd')
        receiver = xml.xpath('//*[local-name()="Receptor"]')[0]
        self.assertEqual(receiver.findtext('{*}Identificacion/{*}Numero'), self.customer.vat)

    def test_dated_in_costa_rica(self):
        """The public visitor of the link has no time zone: in the evening UTC is already the next day."""
        order = self._ticket()
        ticket = order.account_move
        # 18:33 in Costa Rica
        now = (fields.Datetime.now() + timedelta(days=1)).replace(hour=0, minute=33)
        today = now.date() - timedelta(days=1)

        with freeze_time(now):
            invoice = order.with_context(tz=False)._cr_invoice_ticket(self.customer)
            note = ticket.reversal_move_ids
            xmls = [self._signed_xml(note, 'NotaCreditoElectronica_V4.4.xsd'),
                    self._signed_xml(invoice, 'FacturaElectronica_V4.4.xsd')]

        self.assertEqual((note.invoice_date, note.date, invoice.invoice_date), (today, today, today))
        transfer = invoice.line_ids.matched_credit_ids.credit_move_id.move_id
        self.assertEqual(transfer.date, today)
        for xml in xmls:
            issued = xml.xpath('//*[local-name()="FechaEmision"]')[0].text
            self.assertEqual(issued[:10], fields.Date.to_string(today))

    def test_invoice_of_a_sale_charged_without_signal(self):
        """The invoice asked for later is issued with internet and dated when it is issued."""
        order = self._ticket()
        order.cr_offline_sale = True

        invoice = order._cr_invoice_ticket(self.customer)

        self.assertFalse(invoice.cr_offline_sale_datetime)
        self.assertEqual(invoice.number_electronic[41], '1')

    def test_another_total_changes_nothing(self):
        order = self._ticket()
        ticket = order.account_move
        order.lines.price_unit = 900
        with self.assertRaises(UserError):
            order._cr_invoice_ticket(self.customer)
        self.assertEqual(order.account_move, ticket)
        self.assertFalse(ticket.reversal_move_ids)

    def test_customer_of_the_ticket(self):
        """A customer chosen at the till who gave the identification afterwards."""
        order = self._ticket()
        self.walk_in.write({
            'vat': '3101000098', 'identification_id': self.customer.identification_id.id,
            'email': 'contado@example.com'})
        ticket = order.account_move

        invoice = order._cr_invoice_ticket(self.walk_in)

        self.assertEqual(invoice.tipo_documento, 'FE')
        self._assert_settled(ticket, invoice)

    def test_closed_session(self):
        order = self._ticket()
        session = order.session_id
        session.action_pos_session_closing_control()
        self.assertEqual(session.state, 'closed')
        ticket = order.account_move

        invoice = order._cr_invoice_ticket(self.customer)

        self._assert_settled(ticket, invoice)

    def test_session_closes_after_the_change(self):
        order = self._ticket()
        ticket = order.account_move
        invoice = order._cr_invoice_ticket(self.customer)

        order.session_id.action_pos_session_closing_control()

        self.assertEqual(order.session_id.state, 'closed')
        self._assert_settled(ticket, invoice)

    def test_stock_leaves_once(self):
        """A ticket of a session that moves its stock at closing already moved its own."""
        self.company_data['company'].anglo_saxon_accounting = True
        self.config.open_ui()
        self.config.current_session_id.update_stock_at_closing = True
        order = test_pos_einvoice.TestPosEinvoice._sync(self)
        order.account_move.state_tributacion = 'aceptado'
        ticket = order.account_move

        invoice = order._cr_invoice_ticket(self.customer)
        order.session_id.action_pos_session_closing_control()

        self.assertEqual(order.session_id.state, 'closed')
        moves = self.env['stock.move'].search([('product_id', '=', self.product.id)])
        self.assertEqual(sum(moves.mapped('product_uom_qty')), 1)
        self._assert_settled(ticket, invoice)

    def test_foreign_currency(self):
        currency = self.setup_other_currency('USD', rates=[('2000-01-01', 0.002)])
        company = self.company_data['company']
        journals = self.env['account.journal']
        sales = self.config.invoice_journal_id.copy({'name': "Ventas en dólares", 'code': 'VUSD', 'currency_id': currency.id})
        for kind in ('FE', 'TE', 'NC'):
            sales[f'{kind}_sequence_id'] = self.config.invoice_journal_id[f'{kind}_sequence_id']
        journals |= self.env['account.journal'].create(
            {'name': "Caja en dólares", 'code': 'CUSD', 'type': 'cash', 'currency_id': currency.id, 'company_id': company.id})
        self.cash = self.env['pos.payment.method'].create(
            {'name': "Efectivo en dólares", 'journal_id': journals.id})
        self.config = self.env['pos.config'].create({
            'name': "Caja en dólares", 'journal_id': sales.id, 'invoice_journal_id': sales.id,
            'payment_method_ids': [Command.set(self.cash.ids)]})
        order = self._ticket()
        ticket = order.account_move
        self.assertEqual(ticket.currency_id, currency)
        rate = ticket.invoice_currency_rate
        currency.rate_ids.filtered(lambda line: line.name <= fields.Date.context_today(order)).rate = 0.004

        invoice = order._cr_invoice_ticket(self.customer)

        self.assertEqual(invoice.invoice_currency_rate, rate)
        self.assertEqual(ticket.reversal_move_ids.invoice_currency_rate, rate)
        self._assert_settled(ticket, invoice)

    def test_one_invoice_only(self):
        order = self._ticket()
        invoice = order._cr_invoice_ticket(self.customer)
        with self.assertRaises(UserError):
            order._cr_invoice_ticket(self.customer)
        self.assertEqual(order.account_move, invoice)

    def test_returned_sale(self):
        order = self._ticket()
        self._sell(quantity=-1, refunded=order, to_invoice=False, payments=[(self.cash, -1000)])
        self.assertTrue(order._cr_ticket_invoice_blocker())
        with self.assertRaises(UserError):
            order._cr_invoice_ticket(self.customer)
        self.assertEqual(order.account_move.tipo_documento, 'TE')

    def test_sale_on_account(self):
        order = self._ticket(payments=[(self.on_account, 1000)])
        self.assertTrue(order._cr_ticket_invoice_blocker())

    def test_ticket_not_accepted(self):
        order = self._sell()
        for state in ('procesando', 'rechazado'):
            order.account_move.state_tributacion = state
            self.assertTrue(order._cr_ticket_invoice_blocker(), state)
        order.account_move.state_tributacion = 'aceptado'
        self.assertFalse(order._cr_ticket_invoice_blocker())

    def test_ticket_that_waiting_does_not_fix(self):
        order = self._sell()
        for state in ('error', 'firma_invalida'):
            order.account_move.state_tributacion = state
            self.assertIn('Contact us', order._cr_ticket_invoice_blocker(), state)


@tagged('post_install', '-at_install', 'post_install_l10n')
class TestTicketInvoiceLink(TicketInvoiceCommon, HttpCase):

    def _submit(self, order, page, **values):
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        return self.url_open('/pos/ticket/validate', data={
            'csrf_token': token, 'access_token': order.access_token, 'identification_type': '02',
            'vat': '3-101-000097', 'name': "Empresa del enlace", 'email': 'enlace@example.com', **values})

    def test_link(self):
        order = self._ticket()
        order._ensure_access_token()
        ticket = order.account_move
        url = '/pos/ticket/validate?access_token=%s' % order.access_token
        lookup = {'name': "EMPRESA REGISTRADA SA", 'id_code': '02', 'activities': [], 'choices': []}

        page = self.url_open(url)
        self.assertIn('o_cr_pos_ticket_invoice', page.text)
        with patch.object(type(self.env['res.partner']), '_cr_hacienda_lookup', return_value=lookup):
            response = self._submit(order, page)

        self.env.invalidate_all()
        invoice = order.account_move
        self.assertNotEqual(invoice, ticket, response.text[:2000])
        self.assertIn('/my/invoices/%s' % invoice.id, response.url)
        self.assertEqual(invoice.partner_id.vat, '3101000097')
        self.assertEqual(invoice.partner_id.name, "EMPRESA REGISTRADA SA")
        self._assert_settled(ticket, invoice)
        # the link now shows the invoice
        self.assertIn('/my/invoices/%s' % invoice.id, self.url_open(url).url)

    def test_link_never_takes_over_a_partner(self):
        """The same identification as an existing customer: a new partner, that one stays as it was."""
        order = self._ticket()
        order._ensure_access_token()
        page = self.url_open('/pos/ticket/validate?access_token=%s' % order.access_token)
        with patch.object(type(self.env['res.partner']), '_cr_hacienda_lookup', return_value=None):
            self._submit(order, page, vat=self.customer.vat, email='otro@example.com')
        self.env.invalidate_all()
        self.assertNotEqual(order.partner_id, self.customer)
        self.assertEqual(order.account_move.tipo_documento, 'FE')
        self.assertEqual(self.customer.email, 'cliente@example.com')

    def _signed_in_submit(self, **values):
        return self._signed_in_submit_as(self.customer.vat, **values)

    def _signed_in_submit_as(self, vat, **values):
        new_test_user(self.env, login='cliente_portal', groups='base.group_portal',
                      partner_id=self.customer.id, email=self.customer.email)
        self.authenticate('cliente_portal', 'cliente_portal')
        order = self._ticket()
        order._ensure_access_token()
        page = self.url_open('/pos/ticket/validate?access_token=%s' % order.access_token)
        with patch.object(type(self.env['res.partner']), '_cr_hacienda_lookup', return_value=None):
            self._submit(order, page, vat=vat, **values)
        self.env.invalidate_all()
        self.assertEqual(order.account_move.tipo_documento, 'FE')
        return order.account_move.partner_id

    def test_link_stored_receptor_keeps_its_name(self):
        """Hacienda down: what is typed does not rename a receptor the customer already has."""
        receptor = self.customer._cr_third_party_receptor(
            '02', '3101000097', 'enlace@example.com', lookup={'name': "EMPRESA REGISTRADA SA", 'activities': []})
        self.assertEqual(self._signed_in_submit_as('3101000097', name="Otro nombre", email='enlace@example.com'),
                         receptor)
        self.assertEqual(receptor.name, "EMPRESA REGISTRADA SA")

    def test_link_contact_of_a_company(self):
        company = self.env['res.partner'].create({
            'name': "Empresa con contacto", 'is_company': True, 'vat': '3101000096', 'email': 'empresa@example.com',
            'identification_id': self.customer.identification_id.id,
            'country_id': self.env.ref('base.cr').id})
        contact = self.env['res.partner'].create({'name': "Contacto", 'parent_id': company.id,
                                                  'email': 'contacto@example.com'})
        new_test_user(self.env, login='contacto_portal', groups='base.group_portal', partner_id=contact.id,
                      email=contact.email)
        self.authenticate('contacto_portal', 'contacto_portal')
        order = self._ticket()
        order._ensure_access_token()
        page = self.url_open('/pos/ticket/validate?access_token=%s' % order.access_token)
        self.assertIn('value="empresa@example.com"', page.text)
        with patch.object(type(self.env['res.partner']), '_cr_hacienda_lookup', return_value=None):
            self._submit(order, page, vat=company.vat, email='empresa@example.com')
        self.env.invalidate_all()
        self.assertEqual(order.account_move.partner_id, company)

    def test_link_own_identification(self):
        self.assertEqual(self._signed_in_submit(email='Cliente@example.com'), self.customer)

    def test_link_own_identification_other_email(self):
        receptor = self._signed_in_submit(email='facturas@example.com')
        self.assertEqual(receptor.cr_einvoice_requested_by_id, self.customer)
        self.assertEqual(receptor.email, 'facturas@example.com')
        self.assertEqual(self.customer.email, 'cliente@example.com')

    def test_link_wrong_data(self):
        order = self._ticket()
        order._ensure_access_token()
        page = self.url_open('/pos/ticket/validate?access_token=%s' % order.access_token)
        response = self._submit(order, page, vat='12')
        self.assertIn('alert-warning', response.text)
        self.env.invalidate_all()
        self.assertEqual(order.account_move.tipo_documento, 'TE')
