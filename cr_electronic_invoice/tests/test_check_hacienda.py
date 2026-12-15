import base64
import importlib.util
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools import file_path

from ..models import api_facturae

CLAVE = '50626112600310112345600200001010000000007100000007'


@tagged('post_install', '-at_install')
class TestCheckHacienda(TransactionCase):
    """The "check Hacienda" button (action_check_hacienda -> consulta_documentos) on a document that
    Hacienda has just accepted: the customer gets the e-mail with both XMLs, and the issue date stays."""

    def setUp(self):
        super().setUp()
        journal = self.env['account.journal'].create({'name': 'Ventas CR', 'type': 'sale', 'code': 'TCRV'})
        customer = self.env['res.partner'].create({'name': 'Cliente', 'email': 'cliente@example.com'})
        self.invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'journal_id': journal.id, 'partner_id': customer.id,
            'tipo_documento': 'FE', 'number_electronic': CLAVE, 'state_tributacion': 'procesando',
            'date_issuance': '2026-11-26T10:00:00-06:00', 'fname_xml_comprobante': 'FE_' + CLAVE + '.xml',
        })
        # As generate_and_send_invoices stores the signed XML
        self.env['ir.attachment'].create({
            'name': 'FE_' + CLAVE + '.xml', 'datas': base64.b64encode(b'<FacturaElectronica/>'),
            'res_model': 'account.move', 'res_id': self.invoice.id, 'res_field': 'xml_comprobante',
            'mimetype': 'text/xml',
        })

    def _check_hacienda(self, answer=None):
        """Runs the button's check (Hacienda answers 'aceptado' unless told otherwise); returns the attachment
        names of each e-mail sent."""
        sent = []
        self.templates = self.env['mail.template']

        def send_mail(template, res_id, **kwargs):
            self.templates |= template
            ids = [command[1] for command in kwargs.get('email_values', {}).get('attachment_ids', [])]
            sent.append(sorted(self.env['ir.attachment'].browse(ids).mapped('name')))
            return 1

        if answer is None:
            answer = {'ind-estado': 'aceptado', 'respuesta-xml': base64.b64encode(b'<MensajeHacienda/>')}
        with patch.object(api_facturae, 'consulta_clave', return_value=answer), \
                patch.object(type(self.env['mail.template']), 'send_mail', send_mail):
            api_facturae.consulta_documentos(self.invoice, self.invoice, 'api-stag', 'token', False, False)
        return sent

    def test_acceptance_sends_the_e_mail_with_both_xml(self):
        sent = self._check_hacienda()
        self.assertEqual(self.invoice.state_tributacion, 'aceptado')
        self.assertEqual(sent, [['AHC_' + CLAVE + '.xml', 'FE_' + CLAVE + '.xml']])

    def _answers(self):
        return self.env['ir.attachment'].search([
            ('res_model', '=', 'account.move'), ('res_id', '=', self.invoice.id),
            ('res_field', '=', 'xml_respuesta_tributacion')])

    def test_the_answer_is_one_attachment_and_never_an_empty_one(self):
        """A send left an empty AHC and the check added another: the invoice's field read the empty one.
        An answer without XML stores nothing; every later answer replaces the one before."""
        self._check_hacienda({'ind-estado': 'procesando'})
        self.assertFalse(self._answers(), "no XML yet: nothing stored")
        self._check_hacienda()
        self.assertEqual(len(self._answers()), 1)
        second = b'<MensajeHacienda>2</MensajeHacienda>'
        self._check_hacienda({'ind-estado': 'aceptado', 'respuesta-xml': base64.b64encode(second)})
        self.assertEqual(len(self._answers()), 1, "replaced, not added")
        self.invoice.invalidate_recordset()
        self.assertEqual(base64.b64decode(self.invoice.xml_respuesta_tributacion), second)

    def test_the_answer_of_another_key_is_kept_when_the_document_is_sent_again(self):
        """A rejected FEC sent again has a new key: the field reads the new answer and the rejection is not lost."""
        first = b'<MensajeHacienda>rechazado</MensajeHacienda>'
        self._check_hacienda({'ind-estado': 'rechazado', 'respuesta-xml': base64.b64encode(first)})
        rejected = self._answers()
        self.assertEqual(len(rejected), 1)
        self.invoice.number_electronic = self.invoice.number_electronic[:-1] + '9'
        self._check_hacienda({'ind-estado': 'procesando'})
        self.invoice.invalidate_recordset()
        self.assertFalse(self.invoice.xml_respuesta_tributacion, "no answer yet for the new key: the old one is not shown")
        second = b'<MensajeHacienda>aceptado</MensajeHacienda>'
        self._check_hacienda({'ind-estado': 'aceptado', 'respuesta-xml': base64.b64encode(second)})
        self.assertEqual(len(self._answers()), 1)
        self.invoice.invalidate_recordset()
        self.assertEqual(base64.b64decode(self.invoice.xml_respuesta_tributacion), second)
        self.assertTrue(rejected.exists())
        self.assertEqual(base64.b64decode(rejected.datas), first, "the rejected key's answer is still there")
        self.assertFalse(rejected.res_field)

    def test_a_payment_with_an_empty_key_stores_nothing_and_does_not_fail(self):
        payment = self.env['account.payment'].new({})
        api_facturae.store_hacienda_answer(payment, base64.b64encode(b'<MensajeHacienda/>'), key='')

    def test_a_document_without_electronic_key_stores_no_answer(self):
        self.invoice.number_electronic = False
        api_facturae.store_hacienda_answer(self.invoice, base64.b64encode(b'<MensajeHacienda/>'))
        self.assertFalse(self._answers())

    def test_the_migration_keeps_one_answer_with_content(self):
        """Empty AHC beside one with content: the empty goes. Several with content and the same key: the newest stays.
        Another key's answer is never deleted, only detached from the field. Only empty: kept."""
        spec = importlib.util.spec_from_file_location(
            'post_migrate', file_path('cr_electronic_invoice/migrations/19.0.1.8.1/post-migrate.py'))
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        Attachment = self.env['ir.attachment'].sudo()
        values = {'res_model': 'account.move', 'res_field': 'xml_respuesta_tributacion', 'type': 'binary', 'name': 'AHC_1.xml'}
        other = self.invoice.copy()
        alone = self.invoice.copy()
        old_empty = Attachment.create({**values, 'res_id': self.invoice.id, 'datas': b''})
        old_full = Attachment.create({**values, 'res_id': self.invoice.id, 'datas': base64.b64encode(b'<a/>')})
        other_key = Attachment.create({**values, 'name': 'AHC_0.xml', 'res_id': self.invoice.id,
                                       'datas': base64.b64encode(b'<rejected/>')})
        new_full = Attachment.create({**values, 'res_id': self.invoice.id, 'datas': base64.b64encode(b'<b/>')})
        Attachment.create({**values, 'res_id': other.id, 'datas': base64.b64encode(b'<c/>')})
        only_empty = Attachment.create({**values, 'res_id': alone.id, 'datas': b''})
        self.env.flush_all()
        self.assertEqual(migration.clean_empty_answers(self.env.cr), (2, 1))
        self.env.invalidate_all()
        self.assertFalse(old_empty.exists() or old_full.exists())
        self.assertTrue(new_full.exists() and only_empty.exists())
        self.assertTrue(other_key.exists(), "the answer of another key is not deleted")
        self.assertFalse(other_key.res_field, "it only leaves the field")
        self.assertEqual(base64.b64decode(other_key.datas), b'<rejected/>')

    def test_issue_date_is_kept(self):
        self._check_hacienda()
        self.assertEqual(self.invoice.date_issuance, '2026-11-26T10:00:00-06:00')

    def test_an_accepted_document_is_not_mailed_again(self):
        self.invoice.state_tributacion = 'aceptado'
        self.assertEqual(self._check_hacienda(), [])

    def test_accepted_after_an_error_is_mailed_too(self):
        """As the cron: once the button makes it 'aceptado' the cron skips it, so this is the only chance."""
        self.invoice.state_tributacion = 'error'
        self.assertEqual(len(self._check_hacienda()), 1)

    def test_customer_without_e_mail_gets_nothing(self):
        self.invoice.partner_id.email = False
        self.assertEqual(self._check_hacienda(), [])
        self.assertEqual(self.invoice.state_tributacion, 'aceptado')

    def test_no_answer_keeps_the_state_and_mails_nothing(self):
        """Hacienda down: the state is kept, so a later check does not take it for a first acceptance."""
        self.invoice.state_tributacion = 'aceptado'
        self.assertEqual(self._check_hacienda({'status': 503}), [])
        self.assertEqual(self.invoice.state_tributacion, 'aceptado')
        self.assertEqual(self._check_hacienda(), [], "not mailed a second time")

    def test_MIG_151_invalid_signature_is_compared_as_a_whole_state(self):
        """'firma_invalida' is one state: a part of the word is not it, and an answer without state does not fail."""
        self._check_hacienda({'status': 200, 'ind-estado': 'firma_invalida'})
        self.assertEqual((self.invoice.state_tributacion, self.invoice.error_count), ('procesando', 1))
        self.invoice.state_tributacion = 'procesando'
        self._check_hacienda({'status': 200, 'ind-estado': 'firma'})
        self.assertEqual(self.invoice.error_count, 2, "a part of the word goes the way of an unknown state")
        self._check_hacienda({'status': 400})
        self.assertEqual(self.invoice.state_tributacion, 'procesando')

    def test_the_template_of_the_document_is_used(self):
        """The template _get_mail_template gives (a database may set its own), not always Odoo's invoice one."""
        own = self.env.ref('account.email_template_edi_invoice').copy({'name': 'Own invoice template'})
        with patch.object(type(self.invoice), '_get_mail_template', lambda moves: own):
            self.assertEqual(len(self._check_hacienda()), 1)
        self.assertEqual(self.templates, own)

    def test_the_shared_template_is_left_untouched(self):
        template = self.env.ref('account.email_template_edi_invoice')
        before = template.attachment_ids
        self._check_hacienda()
        self.assertEqual(template.attachment_ids, before)
