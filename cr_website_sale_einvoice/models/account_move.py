from odoo import models


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _cr_invoice_link(self):
        """Where the customer asks for the invoice of a ticket, {url, deadline}; False when there is no such page.
        Other modules (point of sale) give it, and the mail and report templates show it."""
        return False
