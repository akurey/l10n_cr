from odoo import models


class ResCompany(models.Model):
    _inherit = 'res.company'

    def _cr_pos_issues_electronic_documents(self):
        """A company of another country, or with the electronic invoicing disabled, invoices as usual."""
        self.ensure_one()
        return self.country_id.code == 'CR' and self.frm_ws_ambiente not in (False, 'disabled')
