import zipfile
from io import BytesIO

from odoo import http
from odoo.http import content_disposition, request


class Binary(http.Controller):
    @http.route('/cr_einvoice/download/<string:xml_hash>', type='http', auth='public')
    def download_by_hash(self, xml_hash, **kw):
        """Gives the signed XML and the tax office answer of the one invoice that owns this secret, nothing else."""
        invoice = request.env['account.move'].sudo().search([('xml_download_hash', '=', xml_hash)], limit=1) \
            if xml_hash else request.env['account.move']
        attachments = invoice._xml_attachments() if invoice else request.env['ir.attachment']
        if not attachments:
            return request.not_found()
        bit_io = BytesIO()
        with zipfile.ZipFile(bit_io, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            for attachment in attachments:
                zip_file.writestr(attachment.name, attachment.raw or b'')
        return request.make_response(bit_io.getvalue(), headers=[
            ('Content-Type', 'application/x-zip-compressed'),
            ('Content-Disposition', content_disposition('%s.zip' % (invoice.number_electronic or invoice.id))),
        ])

    @http.route('/web/binary/download_document', type='http', auth='public')
    def download_document(self, **kw):
        """The old link carried the ids of the invoice and of the files, so anyone could count them: it gives nothing now."""
        return request.not_found()
