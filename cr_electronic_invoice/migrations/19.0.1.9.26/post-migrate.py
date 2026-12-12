from odoo import SUPERUSER_ID, api

from odoo.addons.cr_electronic_invoice.hooks import fill_iva_codes


def migrate(cr, version):
    """The VAT of the standard chart of accounts had no codes of the rate: the XML of a sale came out invalid."""
    fill_iva_codes(api.Environment(cr, SUPERUSER_ID, {}))
