from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    cr_einvoice_default_taxpayers = fields.Boolean(
        related='company_id.cr_einvoice_default_taxpayers', readonly=False)
    cr_einvoice_backend_orders = fields.Boolean(
        related='company_id.cr_einvoice_backend_orders', readonly=False)
