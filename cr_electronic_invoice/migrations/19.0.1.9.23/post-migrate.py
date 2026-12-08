from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """The issuer activity is no longer written when a document is opened: the drafts without one get it now."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['account.move'].search([
        ('state', '=', 'draft'), ('economic_activity_id', '=', False),
        ('move_type', 'in', ('out_invoice', 'out_refund', 'in_invoice', 'in_refund')),
    ])._compute_economic_activity_id()
