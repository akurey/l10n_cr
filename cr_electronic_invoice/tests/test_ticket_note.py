from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae


@tagged('post_install', '-at_install')
class TestTicketNote(TransactionCase):
    """A ticket is sent without receiver, so the notes that correct it are too, even when the customer has an ID."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cr = cls.env.ref('base.cr')
        company = cls.env.company
        juridica = cls.env['identification.type'].search([('code', '=', '02')], limit=1)
        district = cls.env['res.country.district'].search([], limit=1)
        address = {'district_id': district.id, 'county_id': district.county_id.id,
                   'state_id': district.county_id.state_id.id, 'identification_id': juridica.id}
        activity = cls.env['economic.activity'].search([], limit=1)
        company.write({
            'account_fiscal_country_id': cr.id, 'frm_ws_ambiente': 'api-stag',
            'date_expiration_sign': fields.Datetime.add(fields.Datetime.now(), days=365),
            'vat': '3101000001', 'email': 'fe@example.com', 'street': "Calle 1", 'activity_id': activity.id,
            **address,
        })
        cls.customer = cls.env['res.partner'].create({
            'name': "Cliente de prueba", 'vat': '3101000099', 'email': 'cliente@example.com', 'street': "Calle 2",
            'activity_id': activity.id, **address})
        # without taxes: the default tax of a database belongs to the country of its chart, not to this company's
        cls.product = cls.env['product.product'].create(
            {'name': "Producto de prueba", 'cabys_code': '2421200000100', 'taxes_id': [Command.clear()]})

    def _receiver_nodes(self, document, referenced, number, **values):
        """The receiver nodes of the XML of a note that corrects a document of the referenced type."""
        consecutive = '002000010300000%05d' % number
        note = self.env['account.move'].create({
            'move_type': 'out_refund' if document == 'NC' else 'out_invoice', 'partner_id': self.customer.id,
            'tipo_documento': document, 'invoice_date': '2026-11-28', 'ref': '5' * 50,
            'number_electronic': '506281126003101123456' + consecutive + '100000009', 'sequence': consecutive,
            'reference_code_id': self.env['reference.code'].search([('code', '=', '01')], limit=1).id,
            'reference_document_id': self.env['reference.document'].search([('code', '=', referenced)], limit=1).id,
            'invoice_line_ids': [Command.create({'product_id': self.product.id, 'name': "Producto", 'price_unit': 100,
                                                 'quantity': 1})],
            **values,
        })
        signed = []

        def sign(cert, password, xml):
            signed.append(xml)
            return xml.encode()

        with patch.object(api_facturae, 'sign_xml', side_effect=sign), \
                patch.object(api_facturae, 'get_token_hacienda',
                             side_effect=api_facturae.HaciendaUnavailable('not sent in a test')):
            note.generate_and_send_invoice()
        self.assertEqual(len(signed), 1, note.einvoice_error_detail)
        xml = etree.fromstring(signed[0].encode())
        return [etree.QName(node).localname for node in xml
                if etree.QName(node).localname in ('Receptor', 'CodigoActividadReceptor')]

    def test_the_notes_of_a_ticket_have_no_receiver(self):
        self.assertEqual(self._receiver_nodes('NC', '04', 1), [])
        self.assertEqual(self._receiver_nodes('ND', '04', 2), [])

    def test_a_note_that_points_at_a_ticket_has_no_receiver(self):
        ticket = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'tipo_documento': 'TE',
            'invoice_date': '2026-11-28', 'number_electronic': '5' * 50, 'sequence': '00200001040000000001'})
        self.assertEqual(self._receiver_nodes('NC', '99', 4, invoice_id=ticket.id,
                                              reference_document_other="Otro documento"), [])

    def test_the_notes_of_an_invoice_keep_it(self):
        self.assertEqual(self._receiver_nodes('NC', '01', 3), ['CodigoActividadReceptor', 'Receptor'])

    def test_the_debit_note_of_a_ticket_credit_note_has_none_either(self):
        """It refers to the credit note (03), which is the one that refers to the ticket."""
        credit = self.env['account.move'].create({
            'move_type': 'out_refund', 'partner_id': self.customer.id, 'tipo_documento': 'NC',
            'number_electronic': '5' * 50, 'invoice_date': '2026-11-28',
            'reference_document_id': self.env['reference.document'].search([('code', '=', '04')], limit=1).id})
        self.assertEqual(self._receiver_nodes('ND', '03', 5, invoice_id=credit.id), [])
        credit.reference_document_id = self.env['reference.document'].search([('code', '=', '01')], limit=1)
        self.assertEqual(self._receiver_nodes('ND', '03', 6, invoice_id=credit.id),
                         ['CodigoActividadReceptor', 'Receptor'], "the credit note of an invoice has a receiver")
