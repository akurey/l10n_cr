from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    cr_einvoice_default_taxpayers = fields.Boolean(
        string="Electronic Invoice by Default for Taxpayers", default=True,
        help="Orders of a customer registered with an economic activity ask for an electronic invoice (FE) until "
             "they choose otherwise. Off: every order gets an electronic ticket (TE) unless an invoice is asked for.")
    cr_einvoice_backend_orders = fields.Boolean(
        string="Ticket or Invoice on Orders Entered by Sales",
        help="Orders entered in the backend are invoiced as website orders are: FE if the order asks for it and the "
             "billing data is complete, otherwise TE. Off: the invoice keeps the accounting module's own choice. "
             "Export customers are not affected.")
