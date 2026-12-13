from odoo import models


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _post(self, soft=True):
        """The point of sale posts its invoice with _post, which skips the action_post of cr_electronic_invoice: it
        kept the journal's ordinary number, had no key and was never sent to Hacienda. Its posting goes through
        action_post instead (electronic sequence by document type, key and name), which ends in _post."""
        if not self.env.context.get('cr_pos_einvoice'):
            return super()._post(soft=soft)
        moves = self.with_context(cr_pos_einvoice=False)
        electronic = moves.filtered(lambda m: m.state == 'draft' and m.is_sale_document()
                                    and m.company_id._cr_pos_issues_electronic_documents())
        electronic.action_post()
        return electronic | super(AccountMove, moves - electronic)._post(soft=soft)
