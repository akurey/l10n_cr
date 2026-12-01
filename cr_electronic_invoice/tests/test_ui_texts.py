import importlib.util
import os

from lxml import etree

from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval

MIGRATION = '19.0.1.9.1'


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


@tagged('post_install', '-at_install')
class TestPartnerPlaceholder(TransactionCase):
    """The placeholder of the invoice form's partner says «cédula» for Costa Rica, in a database whose Spanish already
    says «RFC» (Odoo's Latin American Spanish): the migration writes it."""

    def test_the_migration_replaces_rfc_with_cedula(self):
        self.env['res.lang']._activate_lang('es_CR')
        view = self.env.ref('account.view_move_form')
        view.update_field_translations('arch_db', {'es_CR': {'Search a name or Tax ID...': 'Buscar nombre o RFC...'}})
        move = self.env['account.move'].with_context(lang='es_CR')
        self.assertIn('Buscar nombre o RFC...', move.get_view(view_type='form')['arch'])
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'migrations', MIGRATION, 'post-migrate.py')
        spec = importlib.util.spec_from_file_location('post_migrate', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.migrate(self.env.cr, '19.0.1.0.0')
        self.env.registry.clear_cache()
        arch = move.get_view(view_type='form')['arch']
        self.assertIn('Buscar nombre o cédula...', arch)
        self.assertNotIn('RFC', arch)
