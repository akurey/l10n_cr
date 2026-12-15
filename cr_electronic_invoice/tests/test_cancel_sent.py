import base64
from unittest.mock import Mock, patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.cr_electronic_invoice.models import api_facturae

# these tests provoke the failures the module logs as errors
LOGGER = 'odoo.addons.cr_electronic_invoice.models.account_move'
API_LOGGER = 'odoo.addons.cr_electronic_invoice.models.api_facturae'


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
    def test_MIG_151_invalid_signature_is_compared_as_a_whole_state(self):
        """The check of the invoices (cron): 'firma_invalida' is one state, a part of the word is not it, and
        an answer without state does not fail the run."""
        move = self._sent('5')
        # the cron looks at every invoice waiting in the database: only this one stays waiting (the test
        # transaction is rolled back)
        self.env['account.move'].search([('id', '!=', move.id), ('state_tributacion', 'in', ('recibido', 'procesando', 'ne'))]
                                        ).write({'state_tributacion': 'error'})

        def check(answer):
            with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                    patch.object(api_facturae, 'consulta_clave', return_value=answer):
                # no limit: the cron orders by last check, so a database with many invoices waiting would
                # leave this one out of the second run
                self.env['account.move']._check_hacienda_for_invoices_company(move.company_id, max_invoices=10 ** 6)

        check({'status': 200, 'ind-estado': 'firma_invalida'})
        self.assertEqual((move.state_tributacion, move.error_count), ('procesando', 1))
        check({'status': 200})
        self.assertEqual((move.state_tributacion, move.error_count), ('procesando', 1), "no state: it waits")
        # With the errors past the limit the 'firma_invalida' answer closes the document with the answer of
        # Hacienda: 'firma' alone, a part of the word, must not
        move.error_count = 11
        with patch.object(api_facturae, 'store_hacienda_answer') as store:
            check({'status': 200, 'ind-estado': 'firma'})
            store.assert_not_called()
            self.assertNotEqual(move.state_email, 'fe_error', "a part of the word is not 'firma_invalida'")
            move.write({'state_tributacion': 'procesando', 'error_count': 11})
            check({'status': 200, 'ind-estado': 'firma_invalida'})
            store.assert_called_once()
            self.assertEqual(move.state_email, 'fe_error')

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

    def _document(self, state, digit, move_type='out_invoice', document='FE'):
        move = self._posted(state, move_type)
        move.write({'number_electronic': digit * 50, 'tipo_documento': document})
        self.env['ir.attachment'].create({
            'name': 'FE.xml', 'datas': base64.b64encode(b'<FacturaElectronica/>'), 'res_model': 'account.move',
            'res_id': move.id, 'res_field': 'xml_comprobante', 'mimetype': 'text/xml',
        })
        move.invalidate_recordset()
        return move

    def test_a_query_that_was_not_answered_does_not_say_hacienda_lacks_the_document(self):
        for code in (401, 403, 408, 429, 404):
            with patch.object(api_facturae.requests, 'get', return_value=Mock(status_code=code, reason="no")), \
                    mute_logger(API_LOGGER):
                answer = api_facturae.consulta_clave('1' * 50, 'token', 'api-stag')
            # only a refusal about the document itself says it is not there
            self.assertEqual(answer['status'], 400 if code == 404 else code)
            self.assertEqual('ind-estado' in answer, code == 404)

    @mute_logger(LOGGER, API_LOGGER)
    def test_the_check_button_keeps_the_state_when_the_query_is_refused(self):
        for state, digit in ((False, '1'), ('ne', '2'), ('procesando', '3')):
            move = self._document(state, digit)
            with patch.object(api_facturae, 'consulta_clave', return_value={'status': 400, 'ind-estado': 'error'}):
                api_facturae.consulta_documentos(move, move, 'api-stag', 'token', False, False)
            self.assertEqual(move.state_tributacion, state)

    @mute_logger(LOGGER, API_LOGGER)
    def test_a_purchase_hacienda_answers_for_is_no_longer_never_received(self):
        """200 without a state yet: they have it, so it cannot be cancelled."""
        move = self._document('ne', '4', move_type='in_invoice', document='FEC')
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', return_value={'status': 200, 'ind-estado': None}):
            self.env['account.move']._check_hacienda_for_invoices_company(move.company_id, max_invoices=1000)
        self.assertEqual(move.state_tributacion, 'procesando')
        with self.assertRaises(UserError), self.env.cr.savepoint():
            move.button_draft()

    @mute_logger(LOGGER, API_LOGGER)
    def test_a_query_that_goes_unanswered_is_counted_and_keeps_the_state(self):
        move = self._document('procesando', '5')
        move.einvoice_check_count = 3
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', return_value={'status': 403, 'text': 'no'}):
            self.env['account.move']._check_hacienda_for_invoices_company(move.company_id, max_invoices=1000)
        self.assertEqual((move.state_tributacion, move.einvoice_check_count), ('procesando', 4))
