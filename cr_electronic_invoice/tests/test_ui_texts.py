import importlib.util
import os

from lxml import etree
from odoo.modules.module import get_manifest
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval

from .. import hooks

MIGRATION = '19.0.1.8.2'


@tagged('post_install', '-at_install')
class TestInvoiceFormButtons(TransactionCase):
    """The send buttons of the invoice form: «Send» only on customers' invoices and credit or debit notes, «Send
    Receiver Message» only on suppliers' ones, neither on a journal entry."""

    def _buttons(self, name):
        arch = self.env['account.move'].get_view(view_type='form')['arch']
        return etree.fromstring(arch).xpath(f"//button[@name='{name}']")

    def _hidden(self, button, move_type, state='posted', display=True, highlight=True, tipo_documento='FE'):
        env = {'move_type': move_type, 'tipo_documento': tipo_documento, 'state': state,
               'display_send_button': display, 'highlight_send_button': highlight}
        return bool(safe_eval(button.get('invisible') or 'False', env))

    def test_send_is_hidden_on_a_journal_entry(self):
        button = self._buttons('action_invoice_sent')[0]
        self.assertTrue(self._hidden(button, 'entry'))
        self.assertTrue(self._hidden(button, 'in_invoice'))
        for move_type in ('out_invoice', 'out_refund'):
            self.assertFalse(self._hidden(button, move_type), move_type)

    def test_a_posted_fec_can_be_sent_to_the_supplier(self):
        """The company issues the FEC and the automatic mail skips it: the button is how the supplier gets it."""
        button = self._buttons('action_invoice_sent')[0]
        self.assertFalse(self._hidden(button, 'in_invoice', tipo_documento='FEC'))
        self.assertFalse(self._hidden(button, 'in_refund', tipo_documento='FEC'))
        self.assertTrue(self._hidden(button, 'in_invoice', state='draft', tipo_documento='FEC'))
        self.assertTrue(self._hidden(button, 'entry', tipo_documento='FEC'), "a journal entry never")

    def test_a_posted_customer_document_has_exactly_one_send_button(self):
        """The core shows its second Send when it is displayable and not highlighted: then ours steps aside, and in
        every other case of a posted document ours is the only one; a draft has none."""
        first, second = self._buttons('action_invoice_sent')[:2]
        for display in (True, False):
            for highlight in (True, False):
                shown = [not self._hidden(btn, 'out_invoice', display=display, highlight=highlight)
                         for btn in (first, second)]
                self.assertEqual(sum(shown), 1, (display, highlight, shown))
        self.assertTrue(self._hidden(first, 'out_invoice', state='draft'))
        self.assertTrue(self._hidden(first, 'out_invoice', state='cancel'))

    def test_send_receiver_message_is_hidden_on_a_journal_entry(self):
        button = self._buttons('action_send_mrs_to_hacienda')[0]
        self.assertTrue(self._hidden(button, 'entry'))
        self.assertTrue(self._hidden(button, 'out_invoice'))
        for move_type in ('in_invoice', 'in_refund'):
            self.assertFalse(self._hidden(button, move_type), move_type)


@tagged('post_install', '-at_install')
class TestPartnerPlaceholder(TransactionCase):
    """The placeholder of the invoice form's partner says «cédula» for Costa Rica, in a database whose Spanish already
    says «RFC» (Odoo's Latin American Spanish, which `account` loads before this module): written on installation and
    on update."""

    def _rfc(self):
        self.env['res.lang']._activate_lang('es_CR')
        view = self.env.ref('account.view_move_form')
        view.update_field_translations('arch_db', {'es_CR': {'Search a name or Tax ID...': 'Buscar nombre o RFC...'}})
        move = self.env['account.move'].with_context(lang='es_CR')
        self.assertIn('Buscar nombre o RFC...', move.get_view(view_type='form')['arch'])
        return move

    def _assert_cedula(self, move):
        self.env.registry.clear_cache()
        arch = move.get_view(view_type='form')['arch']
        self.assertIn('Buscar nombre o cédula...', arch)
        self.assertNotIn('RFC', arch)

    def test_the_installation_writes_cedula(self):
        """A new database: the hook runs after the install and the manifest declares it."""
        move = self._rfc()
        hooks.post_init_hook(self.env)
        self._assert_cedula(move)
        self.assertEqual(get_manifest('cr_electronic_invoice')['post_init_hook'], 'post_init_hook')

    def test_the_migration_replaces_rfc_with_cedula(self):
        move = self._rfc()
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'migrations', MIGRATION, 'post-migrate.py')
        spec = importlib.util.spec_from_file_location('post_migrate', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.migrate(self.env.cr, '19.0.1.0.0')
        self._assert_cedula(move)


@tagged('post_install', '-at_install')
class TestFreeTradeZoneTranslation(TransactionCase):
    """The Free Trade Zone label and help of the customer are in Spanish: the .po entries carry their model reference,
    or Odoo drops them silently."""

    def test_the_label_and_the_help_are_translated(self):
        self.env['res.lang']._activate_lang('es_CR')
        self.env['ir.module.module'].search([('name', '=', 'cr_electronic_invoice')])._update_translations(
            'es_CR', overwrite=True)
        info = self.env['res.partner'].with_context(lang='es_CR').fields_get(
            ['exoneration_free_trade_zone'])['exoneration_free_trade_zone']
        self.assertEqual(info['string'], "Exoneración de Zona Franca")
        self.assertIn("la otorga la ley", info['help'])
