from lxml import etree

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval


@tagged('post_install', '-at_install')
class TestInvoiceFormButtons(TransactionCase):
    """The send buttons of the invoice form: «Send» only on customers' invoices and credit or debit notes, «Send
    Receiver Message» only on suppliers' ones, neither on a journal entry."""

    def _buttons(self, name):
        arch = self.env['account.move'].get_view(view_type='form')['arch']
        return etree.fromstring(arch).xpath(f"//button[@name='{name}']")

    def _hidden(self, button, move_type):
        env = {'move_type': move_type, 'tipo_documento': 'FE', 'state': 'posted'}
        return bool(safe_eval(button.get('invisible') or 'False', env))

    def test_send_is_hidden_on_a_journal_entry(self):
        button = self._buttons('action_invoice_sent')[0]
        self.assertTrue(self._hidden(button, 'entry'))
        self.assertTrue(self._hidden(button, 'in_invoice'))
        for move_type in ('out_invoice', 'out_refund'):
            self.assertFalse(self._hidden(button, move_type), move_type)

    def test_send_receiver_message_is_hidden_on_a_journal_entry(self):
        button = self._buttons('action_send_mrs_to_hacienda')[0]
        self.assertTrue(self._hidden(button, 'entry'))
        self.assertTrue(self._hidden(button, 'out_invoice'))
        for move_type in ('in_invoice', 'in_refund'):
            self.assertFalse(self._hidden(button, move_type), move_type)
