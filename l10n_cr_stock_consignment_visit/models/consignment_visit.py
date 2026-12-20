from odoo import models


class StockConsignmentVisit(models.Model):
    _inherit = 'stock.consignment.visit'

    def _invoice_missing(self, customer):
        reasons = super()._invoice_missing(customer)
        if not customer.vat:
            office = self.with_context(lang=self._office_lang())
            reasons = [office.env._("the customer has no identification (cédula)")] + reasons
        return reasons
