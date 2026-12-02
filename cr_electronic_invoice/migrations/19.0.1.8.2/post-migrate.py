from odoo import SUPERUSER_ID, api
from odoo.addons.cr_electronic_invoice.hooks import set_partner_placeholder


def migrate(cr, version):
    """An update does not overwrite a translation that exists: the «cédula» placeholder is written again."""
    set_partner_placeholder(api.Environment(cr, SUPERUSER_ID, {}))
