from odoo import models


class ResCompany(models.Model):
    _inherit = 'res.company'

    def _cr_pos_issues_electronic_documents(self):
        """A company of another country, or with the electronic invoicing disabled, invoices as usual. So does one
        in a database with cr_electronic_invoice_pos, which gives the sales of the point of sale their consecutive."""
        self.ensure_one()
        if 'number_electronic' in self.env['pos.order']._fields:
            return False
        return self.country_id.code == 'CR' and self.frm_ws_ambiente not in (False, 'disabled')
