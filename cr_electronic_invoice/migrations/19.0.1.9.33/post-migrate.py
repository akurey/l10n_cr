from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    # only the names: a position someone removed is not brought back
    env['account.fiscal.position']._cr_name_in_spanish(env['res.company'].search(
        [('account_fiscal_country_id.code', '=', 'CR')]))
