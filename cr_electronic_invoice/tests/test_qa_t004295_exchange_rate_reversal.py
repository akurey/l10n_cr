from odoo import Command
from odoo.exceptions import MissingError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestExchangeRateOnTotalReversal(TransactionCase):
    """QA coverage for T004295: a credit note that totally annuls a reversed document ("01 Anula Documento
    de Referencia") must keep the same invoice_currency_rate as the document it reverses, or Hacienda
    rejects it with -511. See AccountInvoiceElectronic._cr_copy_exchange_rate_on_total_reversal."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        crc = cls.env.ref('base.CRC')
        crc.active = True
        company.currency_id = crc
        cls.usd = cls.env.ref('base.USD')
        cls.usd.active = True
        cls.env['res.currency.rate'].create({
            'currency_id': cls.usd.id, 'company_id': company.id, 'name': '2026-01-01', 'rate': 1 / 505})
        cls.customer = cls.env['res.partner'].create({'name': "Cliente de prueba"})
        cls.code_01 = cls.env.ref('cr_electronic_invoice.ReferenceCode_1')
        cls.code_02 = cls.env.ref('cr_electronic_invoice.ReferenceCode_2')

    def _invoice(self, rate=1.0 / 530, currency=None):
        return self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.customer.id,
            'currency_id': (currency or self.usd).id,
            'invoice_currency_rate': rate,
            'invoice_line_ids': [Command.create({
                'name': "Vino", 'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})],
        })

    def _note_vals(self, invoice, **extra):
        return {
            'move_type': 'out_refund', 'partner_id': self.customer.id, 'currency_id': invoice.currency_id.id,
            'reversed_entry_id': invoice.id,
            'invoice_line_ids': [Command.create({
                'name': "Vino", 'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})],
            **extra,
        }

    # ------------------------------------------------------------------ correctness, the documented path

    def test_a_whole_annulment_created_like_the_wizard_does_copies_the_rate(self):
        """The reversal wizard passes reversed_entry_id and reference_code_id together in the SAME create()
        vals (account.move._reverse_moves + AccountMoveReversal._prepare_default_reversal): this is the
        path the fix actually covers."""
        invoice = self._invoice(rate=1.0 / 530)
        note = self.env['account.move'].create(
            self._note_vals(invoice, reference_code_id=self.code_01.id))
        self.assertEqual(
            note.invoice_currency_rate, invoice.invoice_currency_rate,
            "the note must report Hacienda the same exchange rate as the annulled invoice")

    def test_an_explicit_rate_in_vals_is_never_overwritten(self):
        invoice = self._invoice(rate=1.0 / 530)
        note = self.env['account.move'].create(
            self._note_vals(invoice, reference_code_id=self.code_01.id, invoice_currency_rate=1.0 / 540))
        self.assertEqual(note.invoice_currency_rate, 1.0 / 540, "an explicit vals rate wins over the copy")

    def test_a_partial_reversal_is_left_untouched(self):
        """reference_code_id 02 "Corrige monto": the fix must not force the invoice's rate here."""
        invoice = self._invoice(rate=1.0 / 530)
        note = self.env['account.move'].create(
            self._note_vals(invoice, reference_code_id=self.code_02.id))
        # Whatever the note's own rate computes to from today's table, it is NOT forced to the invoice's.
        self.assertNotEqual(
            note.invoice_currency_rate, invoice.invoice_currency_rate,
            "a partial correction keeps its own market rate, not the invoice's")

    def test_a_vendor_credit_note_is_not_touched(self):
        """in_refund is out of scope (see _cr_refer_to_reversed_entry's own test_only_customer_credit_notes):
        the method must not crash and must not force any rate on vendor documents."""
        bill = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': self.customer.id, 'currency_id': self.usd.id,
            'invoice_currency_rate': 1.0 / 530,
            'invoice_line_ids': [Command.create({
                'name': "Vino", 'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})],
        })
        note = self.env['account.move'].create({
            'move_type': 'in_refund', 'partner_id': self.customer.id, 'currency_id': self.usd.id,
            'reversed_entry_id': bill.id, 'reference_code_id': self.code_01.id,
            'invoice_line_ids': [Command.create({
                'name': "Vino", 'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})],
        })
        self.assertNotEqual(
            note.invoice_currency_rate, bill.invoice_currency_rate,
            "in_refund is explicitly excluded: its rate is not copied")

    # ------------------------------------------------------------------ gaps found during QA

    def test_a_note_made_outside_the_wizard_also_needs_the_rate_copied(self):
        """A note created with only reversed_entry_id (backend, an import, another module), where
        reference_code_id is filled in afterwards by _cr_refer_to_reversed_entry at action_post time, not
        at create() time, must still end up with the invoice's rate once _cr_refer_to_reversed_entry runs
        and determines it is a whole annulment -- calling it directly here isolates that from action_post's
        other side effects."""
        invoice = self._invoice(rate=1.0 / 530)
        note = self.env['account.move'].create({
            'move_type': 'out_refund', 'partner_id': self.customer.id, 'currency_id': invoice.currency_id.id,
            'reversed_entry_id': invoice.id,  # no reference_code_id yet, like the backend/import flow
            'invoice_line_ids': [Command.create({
                'name': "Vino", 'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})],
        })
        note._cr_refer_to_reversed_entry()
        self.assertEqual(note.reference_code_id, self.code_01, "amounts match: it is a whole annulment")
        self.assertEqual(
            note.invoice_currency_rate, invoice.invoice_currency_rate,
            "a whole annulment made outside the wizard must ALSO keep the invoice's rate")

    def test_a_dangling_reversed_entry_id_does_not_crash_our_own_hook(self):
        """reversed_entry_id is browse()'d with an .exists() check: a stale/dangling id (e.g. a bad import, a
        copy-paste from another record) must not make the hook itself raise MissingError before core even
        gets a chance to run, since this hook runs unconditionally inside AccountInvoiceElectronic.create().
        Calling the hook directly, with no create()/INSERT involved, isolates exactly that: whatever the
        database eventually does with the same dangling id is a separate concern (see the next test)."""
        invoice = self._invoice(rate=1.0 / 530)
        # A ridiculously high id: never assigned by the sequence, so browse() finds no row for it.
        dangling_id = 999999999
        self.assertFalse(self.env['account.move'].browse(dangling_id).exists())
        vals = {
            'move_type': 'out_refund', 'partner_id': self.customer.id, 'currency_id': invoice.currency_id.id,
            'reversed_entry_id': dangling_id, 'reference_code_id': self.code_01.id,
        }
        self.env['account.move']._cr_copy_exchange_rate_on_total_reversal([vals])
        self.assertNotIn(
            'invoice_currency_rate', vals, "a dangling reversed_entry_id must never be read as a rate source")

    # ------------------------------------------------------------------ the real wizard, not a simulation

    def test_wizard_with_no_reference_code_still_copies_the_rate(self):
        """The regression the bot found in review: "Código Referencia" is NOT required on the wizard for
        out_invoice (only for out_refund/in_refund, see account_move_reversal_views.xml), so a user can
        reverse an invoice leaving it empty. Going through the actual wizard end to end (not account.move
        .create() standing in for it) is what catches this: _reverse_moves()'s own copy() sends the lines
        in `line_ids`, not `invoice_line_ids`, so AccountMoveReversal._prepare_default_reversal must set
        invoice_currency_rate itself rather than leaving it to the model-side heuristic."""
        # invoice_date must be set at CREATION, not with a later write(): invoice_currency_rate
        # depends on invoice_date (account/models/account_move.py's _compute_invoice_currency_rate), so
        # writing it afterwards would recompute away the explicit 530 rate below, silently replacing it
        # with whatever the generic currency table resolves to -- which would make this test pass even
        # without the fix, since both documents would then independently land on that SAME table rate.
        invoice = self._invoice(rate=1.0 / 530)
        self.env.company.frm_ws_ambiente = 'disabled'  # posts without calling Hacienda
        invoice.action_post()
        wizard = self.env['account.move.reversal'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({
                'journal_id': invoice.journal_id.id,
                # reference_code_id deliberately left empty, like the bug report.
            })
        wizard.reverse_moves()
        note = wizard.new_move_ids
        self.assertTrue(note)
        self.assertEqual(note.move_type, 'out_refund')
        self.assertFalse(note.reference_code_id, "the scenario under test: the wizard's own field is empty")
        self.assertEqual(
            note.invoice_currency_rate, invoice.invoice_currency_rate,
            "a note reversing the whole invoice must keep its rate even with no reference code chosen")

    def test_a_dangling_reversed_entry_id_is_rejected_by_the_database_not_by_our_hook(self):
        """A genuinely dangling reversed_entry_id was always going to be rejected by Postgres' own foreign
        key constraint (account_move_reversed_entry_id_fkey), with or without cr_electronic_invoice: that
        is correct, and silently stripping it to dodge the error would mask real data corruption instead of
        surfacing it. What this hook must not do is add ITS OWN crash on top, before core/Postgres even get
        a chance to enforce the constraint (that would have been odoo.exceptions.MissingError -- see the
        previous test, which proves the hook itself no longer raises it)."""
        invoice = self._invoice(rate=1.0 / 530)
        with self.assertRaises(Exception) as caught:  # noqa: BLE001 - whatever core/Postgres raise, not ours
            self.env['account.move'].create({
                'move_type': 'out_refund', 'partner_id': self.customer.id, 'currency_id': invoice.currency_id.id,
                'reversed_entry_id': 999999999, 'reference_code_id': self.code_01.id,
                'invoice_line_ids': [Command.create({
                    'name': "Vino", 'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})],
            })
        self.assertNotIsInstance(
            caught.exception, MissingError, "it must fail via the database's own FK constraint, not ours")
