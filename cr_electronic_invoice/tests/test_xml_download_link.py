import io
import zipfile

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import HttpCase


@tagged('post_install', '-at_install')
class TestXmlDownloadLink(HttpCase):
    """The link to download the XML of an invoice opens only that invoice, with a secret that is not its id."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        partner = cls.env['res.partner'].create({'name': "Cliente de prueba"})
        line = {'name': "Línea de prueba", 'price_unit': 1000, 'tax_ids': []}
        cls.invoices = cls.env['account.move']
        cls.attachments = {}
        for number in ('50601010100000000000000000000000000000000000000001', '50601010100000000000000000000000000000000000000002'):
            invoice = cls.env['account.move'].create({
                'move_type': 'out_invoice', 'partner_id': partner.id,
                'invoice_line_ids': [Command.create(line)]})
            invoice.write({'number_electronic': number, 'tipo_documento': 'FE'})
            attachment = cls.env['ir.attachment'].create({
                'name': f'FE_{number}.xml', 'res_model': 'account.move', 'res_id': invoice.id,
                'res_field': 'xml_comprobante', 'raw': b'<xml>%s</xml>' % number.encode()})
            cls.invoices |= invoice
            cls.attachments[invoice.id] = attachment

    def _names(self, response):
        return zipfile.ZipFile(io.BytesIO(response.content)).namelist()

    def test_the_link_with_its_hash_gives_only_its_invoice(self):
        first, second = self.invoices
        url = first.get_xml_document(first.id)
        self.assertIn('/cr_einvoice/download/', url)
        hash_first = url.rsplit('/', 1)[1]
        self.assertGreaterEqual(len(hash_first), 32)
        self.assertNotEqual(hash_first, second.get_xml_document(second.id).rsplit('/', 1)[1])
        # The same invoice keeps its link.
        self.assertEqual(url, first.get_xml_document(first.id))
        response = self.url_open(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._names(response), [f'FE_{first.number_electronic}.xml'])

    def test_without_the_hash_or_with_another_nothing_comes_out(self):
        first = self.invoices[0]
        first.get_xml_document(first.id)
        for url in ('/cr_einvoice/download/', '/cr_einvoice/download/nope', f'/cr_einvoice/download/{first.id}'):
            with self.subTest(url=url):
                self.assertEqual(self.url_open(url).status_code, 404)

    def test_the_old_link_with_ids_gives_no_file(self):
        first = self.invoices[0]
        attachment = self.attachments[first.id]
        url = f'/web/binary/download_document?tab_id={[attachment.id]}&invoice_id={first.id}'
        response = self.url_open(url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b'PK', response.content[:2])

    def test_a_portal_user_gets_the_link_though_the_hash_is_for_system_only(self):
        portal = new_test_user(self.env, 'portal_xml_user', groups='base.group_portal')
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': portal.partner_id.id,
            'invoice_line_ids': [Command.create({'name': "Línea de prueba", 'price_unit': 1000, 'tax_ids': []})]})
        invoice.write({'number_electronic': '5' * 50, 'tipo_documento': 'FE'})
        self.assertFalse(invoice.sudo().xml_download_hash)
        # What the portal template calls: the button must work for the portal user, who cannot read the field.
        url = invoice.with_user(portal).get_xml_document(invoice.id)
        self.assertEqual(url, f'/cr_einvoice/download/{invoice.sudo().xml_download_hash}')
        self.assertGreaterEqual(len(invoice.sudo().xml_download_hash), 32)
        self.assertEqual(url, invoice.with_user(portal).get_xml_document(invoice.id))
        with self.assertRaises(AccessError):
            invoice.with_user(portal).xml_download_hash  # noqa: B018
