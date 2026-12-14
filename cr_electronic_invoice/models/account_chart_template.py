from odoo import models


class AccountChartTemplate(models.AbstractModel):
    _inherit = 'account.chart.template'

    def _post_load_data(self, template_code, company, template_data):
        result = super()._post_load_data(template_code, company, template_data)
        if template_code == 'cr':
            company = company or self.env.company
            self.env['account.fiscal.position']._cr_ensure_positions(company)
        return result
