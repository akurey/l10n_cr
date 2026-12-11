
from odoo import models, fields

from ..models.reference_code import MANUAL_REFERENCE_CODE_DOMAIN


class AccountMoveReversal(models.TransientModel):
    _inherit = "account.move.reversal"
    """
    Account move reversal wizard, it cancel an account move by reversing it.
    """

    reference_code_id = fields.Many2one("reference.code", string="Reference Code",
                                        domain=MANUAL_REFERENCE_CODE_DOMAIN)
    reference_document_id = fields.Many2one("reference.document", string="Reference Document")
    reference_code_other = fields.Char(string="Other reference code")
    reference_document_other = fields.Char(string="Other reference document type")
    reference_code_code = fields.Char(related="reference_code_id.code")
    reference_document_code = fields.Char(related="reference_document_id.code")
    # See account_move.py's AccountInvoiceElectronic.frm_ws_ambiente for why
    # this can't just be "company_id.frm_ws_ambiente" in the view.
    frm_ws_ambiente = fields.Selection(related="company_id.frm_ws_ambiente")

    def _prepare_default_reversal(self, move):
        default_values = super()._prepare_default_reversal(move)

        # Se realiza de esta forma ya que se pueden revertir documentos de tipo "entry" (asientos contables),
        # y no es necesario completar la información electrónica en estos documentos
        if move.move_type == 'entry':
            return {**default_values}
        # R1705(no-else-return)
        tipo_doc = False
        if move.tipo_documento in ('FE', 'TE') and move.state_tributacion == 'rechazado':
            tipo_doc = 'NC'
        elif move.move_type == 'out_refund':
            tipo_doc = 'ND'
        elif move.move_type == 'out_invoice':
            tipo_doc = 'NC'
        elif move.move_type == 'in_invoice':
            tipo_doc = 'NC'
        elif move.move_type == 'in_refund':
            tipo_doc = 'ND'

        fe_values = {'invoice_id': move.id,
                     'tipo_documento': tipo_doc,
                     'reference_code_id': self.reference_code_id.id,
                     'reference_document_id': self.reference_document_id.id,
                     'reference_code_other': self.reference_code_other,
                     'reference_document_other': self.reference_document_other,
                     'economic_activity_id': move.economic_activity_id.id,
                     'receiver_economic_activity_id': (
                         move.receiver_economic_activity_id.id
                         if move.move_type in ('out_invoice', 'out_refund') else False),
                     'payment_methods_id': move.payment_methods_id.id,
                     'state_tributacion': False}

        if move.move_type == 'out_invoice' and not self.reference_code_id and move.invoice_currency_rate:
            # "Código Referencia" is only required by the view for out_refund/in_refund (see
            # account_move_reversal_views.xml): a user reversing an invoice can leave it empty, and
            # AccountInvoiceElectronic._cr_refer_to_reversed_entry will later fill it in at action_post,
            # comparing totals to decide "01 Anula Documento de Referencia" (whole) vs "02 Corrige
            # monto" (partial). That is too late to copy the exchange rate safely (see
            # _cr_copy_exchange_rate_on_total_reversal's docstring), and the model-side hook that runs
            # at create() cannot preview it either in this case: core's reverse_moves() -> copy() sends
            # the lines in `line_ids`, not `invoice_line_ids`, so the hook's whole-reversal preview
            # never sees them and conservatively leaves the rate untouched.
            #
            # No heuristic is needed here, though: this wizard never lets the user reduce the amount
            # before the note is created (there is no partial-refund option on this form -- that is
            # only ever done by editing the draft note's lines afterwards), so every note it builds for
            # an out_invoice is, at creation time, a full copy of that invoice's amount. The rate can be
            # set unconditionally.
            fe_values['invoice_currency_rate'] = move.invoice_currency_rate

        return {**default_values, **fe_values}
