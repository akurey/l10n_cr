from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """The due date of the keys already loaded is read from the key itself: it was left at its 1985 default unless
    somebody had pressed the connection test."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['res.company'].with_context(active_test=False).search([]).filtered('signature')._cr_set_key_expiration()
