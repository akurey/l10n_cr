import base64
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.cr_electronic_invoice.models import api_facturae

# these tests provoke the failures the module logs as errors
LOGGER = 'odoo.addons.cr_electronic_invoice.models.account_move'


@tagged('post_install', '-at_install')
class TestCancelSentDocument(AccountTestInvoicingCommon):

    def _posted(self, state, move_type='out_invoice'):
        move = self.env['account.move'].create({
            'move_type': move_type, 'partner_id': self.partner_a.id, 'invoice_date': '2026-01-01',
            'invoice_line_ids': [Command.create({'name': "Línea de prueba", 'quantity': 1, 'price_unit': 1000,
                                                 'tax_ids': []})],
        })
        move.action_post()
        move.state_tributacion = state
        return move.with_context(lang='en_US')  # the tests read the messages in English

    @mute_logger(LOGGER)
    def test_a_document_at_hacienda_stays_posted(self):
        for state in ('aceptado', 'recibido', 'procesando'):
            for move_type, note in (('out_invoice', "credit note"), ('out_refund', "debit note")):
                move = self._posted(state, move_type)
                cancel = lambda move=move: move.write({'state': 'cancel'})  # noqa: E731
                for action in (move.button_draft, move.button_cancel, cancel):
                    with self.assertRaisesRegex(UserError, note), self.env.cr.savepoint():
                        action()
                self.assertEqual(move.state, 'posted')

    @mute_logger(LOGGER)
    def test_a_document_hacienda_does_not_have_can_be_cancelled(self):
        for state in (False, 'rechazado', 'error', 'na', 'ne'):
            move = self._posted(state)
            move.button_draft()
            move.button_cancel()
            self.assertEqual(move.state, 'cancel')

    @mute_logger(LOGGER)
    def test_a_document_still_processing_is_not_sent_again_nor_given_up(self):
        move = self._posted('procesando')
        move.write({'number_electronic': '5' * 50, 'einvoice_check_count': 9, 'tipo_documento': 'FE'})
        self.env['ir.attachment'].create({
            'name': 'FE.xml', 'datas': base64.b64encode(b'<FacturaElectronica/>'), 'res_model': 'account.move',
            'res_id': move.id, 'res_field': 'xml_comprobante', 'mimetype': 'text/xml',
        })
        move.invalidate_recordset()
        company = move.company_id
        company.einvoice_issue_email = 'facturacion@example.com'
        Mail = self.env['mail.mail'].sudo()
        before = Mail.search_count([('email_to', '=', 'facturacion@example.com')])
        answer = {'status': 200, 'ind-estado': 'procesando'}
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', return_value=answer):
            for _run in range(3):
                self.env['account.move']._check_hacienda_for_invoices_company(company, max_invoices=1000)
        self.assertEqual(move.state_tributacion, 'procesando')
        self.assertEqual(Mail.search_count([('email_to', '=', 'facturacion@example.com')]), before + 1, "told once")

    @mute_logger(LOGGER)
    def test_one_hacienda_took_and_does_not_list_yet_is_not_sent_again(self):
        move = self._posted('procesando')
        move.write({'number_electronic': '6' * 50, 'tipo_documento': 'FE'})
        self.env['ir.attachment'].create({
            'name': 'FE.xml', 'datas': base64.b64encode(b'<FacturaElectronica/>'), 'res_model': 'account.move',
            'res_id': move.id, 'res_field': 'xml_comprobante', 'mimetype': 'text/xml',
        })
        move.invalidate_recordset()
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', return_value={'status': 400}):
            self.env['account.move']._check_hacienda_for_invoices_company(move.company_id, max_invoices=1000)
        self.assertEqual(move.state_tributacion, 'procesando')

    def _sent(self, number):
        move = self._posted('procesando')
        move.write({'number_electronic': number * 50, 'tipo_documento': 'FE'})
        self.env['ir.attachment'].create({
            'name': 'FE.xml', 'datas': base64.b64encode(b'<FacturaElectronica/>'), 'res_model': 'account.move',
            'res_id': move.id, 'res_field': 'xml_comprobante', 'mimetype': 'text/xml',
        })
        move.invalidate_recordset()
        return move

    @mute_logger(LOGGER)
    def test_a_refused_or_failed_query_changes_nothing(self):
        move = self._sent('7')
        with patch.object(api_facturae, 'consulta_clave', return_value={'status': 400, 'ind-estado': 'error'}):
            api_facturae.consulta_documentos(move, move, 'api-stag', 'token', False, False)
        self.assertEqual(move.state_tributacion, 'procesando')
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', side_effect=ValueError("not JSON")):
            self.env['account.move']._check_hacienda_for_invoices_company(move.company_id, max_invoices=1000)
        self.assertEqual(move.state_tributacion, 'procesando')

    @mute_logger(LOGGER)
    def test_one_hacienda_may_not_have_is_sent_again_and_stays_protected(self):
        move = self._sent('4')
        move.einvoice_resend = True
        sent = []
        answers = [api_facturae.HaciendaUnavailable("down"), {'status': 202, 'text': ''}]

        def send(inv, token, date, xml, env):
            sent.append(xml)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'send_xml_fe', send):
            move._cr_einvoice_resend_unconfirmed()
            self.assertTrue(move.einvoice_resend)
            self.assertEqual(move.state_tributacion, 'procesando')
            move._cr_einvoice_resend_unconfirmed()
        self.assertFalse(move.einvoice_resend)
        self.assertEqual(move.state_tributacion, 'procesando')
        self.assertEqual(sent[-1], b'<FacturaElectronica/>', "the signed XML, encoded only once")
        move.einvoice_resend = True
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'send_xml_fe', return_value={'status': 400, 'text': "No"}):
            with patch.object(api_facturae, 'consulta_clave', return_value={'status': 200}):
                move._cr_einvoice_resend_unconfirmed()
            self.assertEqual(move.state_tributacion, 'procesando', "Hacienda has it after all")
            move.einvoice_resend = True
            with patch.object(api_facturae, 'consulta_clave', return_value={'status': 400}):
                move._cr_einvoice_resend_unconfirmed()
        self.assertEqual(move.state_tributacion, 'ne')

    @mute_logger(LOGGER)
    def test_no_state_or_one_error_after_long_waiting_keeps_it(self):
        move = self._sent('3')
        move.einvoice_check_count = 50
        for answer in ({'status': 200}, {'status': 200, 'ind-estado': 'error'}):
            with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                    patch.object(api_facturae, 'consulta_clave', return_value=answer):
                self.env['account.move']._check_hacienda_for_invoices_company(move.company_id, max_invoices=1000)
            self.assertEqual(move.state_tributacion, 'procesando', answer)

    @mute_logger(LOGGER)
    def test_a_processing_answer_ends_the_errors_and_an_unreadable_check_waits(self):
        move = self._sent('2')
        move.write({'error_count': 40, 'einvoice_resend': True})
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'):
            with patch.object(api_facturae, 'send_xml_fe', return_value={'status': 400, 'text': "No"}), \
                    patch.object(api_facturae, 'consulta_clave', side_effect=ValueError("not JSON")):
                move._cr_einvoice_resend_unconfirmed()
            self.assertEqual((move.state_tributacion, move.einvoice_resend), ('procesando', True))
            with patch.object(api_facturae, 'consulta_clave',
                              return_value={'status': 200, 'ind-estado': 'procesando'}):
                self.env['account.move']._check_hacienda_for_invoices_company(move.company_id, max_invoices=1000)
        self.assertEqual(move.error_count, 0)

    @mute_logger(LOGGER)
    def test_the_queue_gives_every_document_a_turn(self):
        first, second = self._sent('8'), self._sent('9')
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', return_value={'status': 500}):
            self.env['account.move']._check_hacienda_for_invoices_company(first.company_id, max_invoices=1)
            self.assertTrue(first.einvoice_checked_at)
            self.assertFalse(second.einvoice_checked_at)
            self.env['account.move']._check_hacienda_for_invoices_company(first.company_id, max_invoices=1)
        self.assertTrue(second.einvoice_checked_at)

    @mute_logger(LOGGER)
    def test_an_old_detail_does_not_stay_on_a_document_hacienda_took(self):
        move = self._posted('ne')
        move.einvoice_error_detail = "An earlier attempt"
        move.state_tributacion = 'procesando'
        self.assertFalse(move.einvoice_error_detail)
