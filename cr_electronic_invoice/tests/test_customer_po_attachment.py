import base64
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae

CLAVE = '50626112600310112345600200001010000000007100000007'


@tagged('post_install', '-at_install')
class TestCustomerPoAttachment(TransactionCase):
    """T004299: the customer's own Purchase Order, when attached to the invoice, must ride along
    with the two Hacienda XMLs in every outgoing acceptance e-mail - the automatic cron
    (_check_hacienda_for_invoices_company) and the manual send (action_invoice_sent_mass).

    akcr defines the field (account.move.customer_po_attachment) that an akcr-less
    cr_electronic_invoice install never sees - these tests only create the underlying
    ir.attachment with res_field='customer_po_attachment' directly, exactly like the production
    code looks it up, so they do not depend on akcr being installed.
    """

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.company.frm_ws_ambiente = 'api-stag'
        journal = self.env['account.journal'].create({'name': 'Ventas CR', 'type': 'sale', 'code': 'TCRPO'})
        customer = self.env['res.partner'].create({'name': 'Cliente', 'email': 'cliente@example.com'})
        self.invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'journal_id': journal.id, 'partner_id': customer.id,
            'tipo_documento': 'FE', 'number_electronic': CLAVE, 'state_tributacion': 'procesando',
            'date_issuance': '2026-11-26T10:00:00-06:00', 'fname_xml_comprobante': 'FE_' + CLAVE + '.xml',
        })
        self.env['ir.attachment'].create({
            'name': 'FE_' + CLAVE + '.xml', 'datas': base64.b64encode(b'<FacturaElectronica/>'),
            'res_model': 'account.move', 'res_id': self.invoice.id, 'res_field': 'xml_comprobante',
            'mimetype': 'text/xml',
        })
        # _check_hacienda_for_invoices_company only looks at posted moves; bypasses action_post
        # (accounting setup is irrelevant here), same as test_send_errors.py's cron tests.
        self.env.cr.execute("UPDATE account_move SET state = 'posted' WHERE id = %s", (self.invoice.id,))
        self.invoice.invalidate_recordset()

    def _attach_po(self):
        self.env['ir.attachment'].create({
            'name': 'po.pdf', 'datas': base64.b64encode(b'%PDF-fake-po%'),
            'res_model': 'account.move', 'res_id': self.invoice.id, 'res_field': 'customer_po_attachment',
            'mimetype': 'application/pdf',
        })

    # ------------------------------------------------------------------ cron

    def _check_hacienda_cron(self):
        """Runs the cron (Hacienda answers 'aceptado'); returns the attachment names of each
        e-mail sent, same helper shape as TestCheckHacienda._check_hacienda."""
        sent = []
        self.templates = self.env['mail.template']

        def send_mail(template, res_id, **kwargs):
            self.templates |= template
            ids = [command[1] for command in kwargs.get('email_values', {}).get('attachment_ids', [])]
            sent.append(sorted(self.env['ir.attachment'].browse(ids).mapped('name')))
            return 1

        answer = {'status': 200, 'ind-estado': 'aceptado', 'respuesta-xml': base64.b64encode(b'<MensajeHacienda/>')}
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token'), \
                patch.object(api_facturae, 'consulta_clave', return_value=answer), \
                patch.object(type(self.env['mail.template']), 'send_mail', send_mail):
            self.env['account.move']._check_hacienda_for_invoices_company(self.company)
        return sent

    def test_cron_includes_the_customer_po_when_attached(self):
        self._attach_po()
        sent = self._check_hacienda_cron()
        self.assertEqual(sent, [sorted(['AHC_' + CLAVE + '.xml', 'FE_' + CLAVE + '.xml', 'po.pdf'])])

    def test_cron_sends_only_the_xmls_without_a_po(self):
        sent = self._check_hacienda_cron()
        self.assertEqual(sent, [sorted(['AHC_' + CLAVE + '.xml', 'FE_' + CLAVE + '.xml'])])

    def test_cron_ignores_a_po_on_a_credit_note(self):
        """customer_po_attachment is only relevant for move_type == 'out_invoice' (see
        res.partner.requires_customer_po and the invoice view) - a stray attachment under that
        res_field on an out_refund (e.g. via direct API access) is not mailed."""
        self.env.cr.execute("UPDATE account_move SET move_type = 'out_refund' WHERE id = %s", (self.invoice.id,))
        self.invoice.invalidate_recordset()
        self._attach_po()
        sent = self._check_hacienda_cron()
        self.assertNotIn('po.pdf', sent[0])

    def test_cron_leaves_the_shared_template_untouched(self):
        template = self.env.ref('account.email_template_edi_invoice')
        before = template.attachment_ids
        self._attach_po()
        self._check_hacienda_cron()
        self.assertEqual(template.attachment_ids, before)

    # ------------------------------------------------------------------ manual "Send" (mass)

    def test_manual_mass_send_includes_the_customer_po_when_attached(self):
        self._attach_po()
        sent = []

        def send_mail(template, res_id, **kwargs):
            ids = [command[1] for command in kwargs.get('email_values', {}).get('attachment_ids', [])] or \
                [att.id for att in template.attachment_ids]
            sent.append(sorted(self.env['ir.attachment'].browse(ids).mapped('name')))
            return 1

        self.invoice.fname_xml_respuesta_tributacion = 'AHC_' + CLAVE + '.xml'
        self.env['ir.attachment'].create({
            'name': 'AHC_' + CLAVE + '.xml', 'datas': base64.b64encode(b'<MensajeHacienda/>'),
            'res_model': 'account.move', 'res_id': self.invoice.id, 'res_field': 'xml_respuesta_tributacion',
            'mimetype': 'text/xml',
        })
        with patch.object(type(self.env['mail.template']), 'send_mail', send_mail):
            self.invoice.action_invoice_sent_mass()
        self.assertEqual(sent, [sorted(['AHC_' + CLAVE + '.xml', 'FE_' + CLAVE + '.xml', 'po.pdf'])])
