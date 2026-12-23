from odoo import models


class ResCompany(models.Model):
    _inherit = 'res.company'

    def _cr_stag_sequence_plan(self, highest):
        """Each till numbers its documents with its own sequences, under its own branch and terminal."""
        plan = super()._cr_stag_sequence_plan(highest)
        PosConfig = self.env['pos.config']
        sequence_fields = [(field, kind) for field, kind, _code, _name in PosConfig.SEQUENCE_KINDS]
        for config in PosConfig.sudo().with_context(active_test=False).search([('company_id', '=', self.id)]):
            self._cr_stag_add_sequences(plan, config, (config.sucursal, config.terminal), sequence_fields)
        return plan
