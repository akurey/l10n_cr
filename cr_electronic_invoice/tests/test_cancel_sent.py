import base64
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.cr_electronic_invoice.models import api_facturae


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
        return move

    def test_a_document_at_hacienda_stays_posted(self):
        for state in ('aceptado', 'recibido', 'procesando'):
            for move_type, note in (('out_invoice', "credit note"), ('out_refund', "debit note")):
                move = self._posted(state, move_type)
                for action in (move.button_draft, move.button_cancel, lambda move=move: move.write({'state': 'cancel'})):
                    with self.assertRaisesRegex(UserError, note), self.env.cr.savepoint():
                        action()
                self.assertEqual(move.state, 'posted')

    def test_a_document_hacienda_does_not_have_can_be_cancelled(self):
        for state in (False, 'rechazado', 'error', 'na', 'ne'):
            move = self._posted(state)
            move.button_draft()
            move.button_cancel()
            self.assertEqual(move.state, 'cancel')

    def test_a_document_still_processing_is_not_sent_again_nor_given_up(self):
        move = self._posted('procesando')
        move.write({'number_electronic': '5' * 50, 'error_count': 9, 'tipo_documento': 'FE'})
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
