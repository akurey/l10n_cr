import base64
from unittest.mock import patch

from odoo.addons.cr_electronic_invoice.models import api_facturae
from odoo.addons.cr_electronic_invoice.models.account_move import MAX_SEND_ATTEMPTS
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import CrPosCase

ACCEPTED_FOR_PROCESSING = {'status': 202, 'text': ''}
ACCEPTED = {'status': 200, 'ind-estado': 'aceptado', 'respuesta-xml': base64.b64encode(b'<r/>').decode()}
NO_CONNECTION = {'status': -1, 'text': 'sin señal'}
NOT_LISTED = {'status': 400, 'ind-estado': 'error'}  # what consulta_clave makes of any other 4xx
NO_STATE = {'status': 200, 'ind-estado': None, 'respuesta-xml': None}
PROCESSING = {'status': 200, 'ind-estado': 'procesando', 'respuesta-xml': None}


@tagged('post_install', '-at_install')
class TestQueryCut(CrPosCase):

    def _sent_sales(self):
        sales = self._sell(1, self.customer) + self._sell(2, self.customer)
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token de prueba'), \
                patch.object(api_facturae, 'send_xml_fe', return_value=ACCEPTED_FOR_PROCESSING):
            self.env['pos.order']._validahacienda_pos(20)
        self.assertEqual(sales.mapped('state_tributacion'), ['procesando', 'procesando'])
        return sales

    def _query(self, tokens, answers, mail_error=None):
        """The query cron on its own cursor, so a failure loses what was not committed, as in production."""
        template = self.registry['mail.template']
        with patch.object(api_facturae, 'get_token_hacienda', side_effect=tokens), \
                patch.object(api_facturae, 'consulta_clave', side_effect=answers) as query, \
                patch.object(api_facturae, 'send_xml_fe') as send, \
                patch.object(template, 'send_mail', autospec=True, side_effect=mail_error) as mail, \
                self.enter_registry_test_mode(), self.env.registry.cursor() as cr:
            self.env(cr=cr)['pos.order']._consultahacienda_pos(20)
        self.env.invalidate_all()
        send.assert_not_called()
        return [call.args[0] for call in query.call_args_list], mail.call_count

    def _cut_then_resume(self, tokens, answers):
        sales = self._sent_sales()
        asked, mails = self._query(tokens, answers)
        answered = sales.filtered(lambda sale: sale.state_tributacion == 'aceptado')
        self.assertEqual(len(answered), 1, "what Hacienda answered before the cut is kept")
        self.assertEqual(answered.state_email, 'sent')
        self.assertEqual(mails, 1)
        pending = sales - answered
        self.assertEqual(pending.state_tributacion, 'procesando')
        asked, mails = self._query(['token de prueba'], [ACCEPTED])
        self.assertEqual(asked, [pending.number_electronic], "only the rest is asked about")
        self.assertEqual(mails, 1, "no customer gets the mail twice")
        self.assertEqual(sales.mapped('state_tributacion'), ['aceptado', 'aceptado'])

    def test_hacienda_down_at_the_token_keeps_what_was_answered(self):
        self._cut_then_resume(['token de prueba', api_facturae.HaciendaUnavailable("sin señal")], [ACCEPTED])

    def test_connection_lost_at_the_query_keeps_what_was_answered(self):
        self._cut_then_resume(['token de prueba'] * 2, [ACCEPTED, NO_CONNECTION])

    def test_an_answer_that_cannot_be_read_does_not_stop_the_others(self):
        sales = self._sent_sales()
        self._query(['token de prueba'] * 2, [ValueError("respuesta ilegible"), ACCEPTED])
        self.assertEqual(sorted(sales.mapped('state_tributacion')), ['aceptado', 'procesando'])

    def test_a_mail_that_fails_keeps_the_acceptance_for_the_resend_cron(self):
        sales = self._sent_sales()
        self._query(['token de prueba'] * 2, [ACCEPTED, ACCEPTED], mail_error=ValueError("plantilla rota"))
        self.assertEqual(sales.mapped('state_tributacion'), ['aceptado', 'aceptado'])
        self.assertEqual(sales.mapped('state_email'), [False, False])
        with patch.object(self.registry['mail.template'], 'send_mail', autospec=True) as mail:
            self.env['pos.order']._reenviacorreos_pos(20)
        self.assertEqual(sorted(call.args[1] for call in mail.call_args_list if call.args[1] in sales.ids),
                         sorted(sales.ids), "each customer gets the ticket once")
        self.assertEqual(sales.mapped('state_email'), ['sent', 'sent'])

    def test_refused_credentials_fail_the_run_and_keep_what_was_answered(self):
        sales = self._sent_sales()
        failed = False
        try:  # not assertRaises: its savepoint would also undo what the run committed
            self._query(['token de prueba', UserError("credenciales")], [ACCEPTED])
        except UserError:
            failed = True
        self.assertTrue(failed, "the cron run fails, so someone can see it")
        self.env.invalidate_all()
        self.assertEqual(sorted(sales.mapped('state_tributacion')), ['aceptado', 'procesando'])

    def _assert_waits_then_accepted(self, answer):
        sales = self._sent_sales()
        for _run in range(6):
            self._query(['token de prueba'] * 2, [answer] * 2)
        self.assertEqual(sales.mapped('state_tributacion'), ['procesando', 'procesando'])
        self.assertEqual(sales.mapped('state_email'), [False, False])
        self._query(['token de prueba'] * 2, [ACCEPTED] * 2)
        self.assertEqual(sales.mapped('state_tributacion'), ['aceptado', 'aceptado'])

    def test_a_ticket_just_sent_and_not_listed_yet_keeps_waiting(self):
        self._assert_waits_then_accepted(NOT_LISTED)

    def test_an_answer_without_a_state_keeps_the_ticket_waiting(self):
        self._assert_waits_then_accepted(NO_STATE)

    def test_a_ticket_hacienda_is_processing_stays_in_the_queue(self):
        self._assert_waits_then_accepted(PROCESSING)

    def test_a_ticket_never_listed_ends_up_needing_someone(self):
        sales = self._sent_sales()
        for _run in range(MAX_SEND_ATTEMPTS + 1):
            self._query(['token de prueba'] * 2, [NOT_LISTED] * 2)
        self.assertEqual(sales.mapped('state_tributacion'), ['error', 'error'])
        self.assertIn(str(MAX_SEND_ATTEMPTS), ''.join(sales[0].message_ids.mapped('body')))

    def test_orders_that_always_fail_do_not_keep_the_others_from_being_asked(self):
        sales = self.env['pos.order']
        for _i in range(23):
            sales += self._sell(1, self.customer)
        with patch.object(api_facturae, 'get_token_hacienda', return_value='token de prueba'), \
                patch.object(api_facturae, 'send_xml_fe', return_value=ACCEPTED_FOR_PROCESSING):
            for _run in range(2):
                self.env['pos.order']._validahacienda_pos(20)
        self.assertEqual(set(sales.mapped('state_tributacion')), {'procesando'})
        # more than the 20 of a run always fail; the ones that would answer come last in the model's order
        good = self.env['pos.order'].search([('id', 'in', sales.ids)])[-2:]
        keys = set(good.mapped('number_electronic'))

        def answer(key, *args):
            if key in keys:
                return ACCEPTED
            raise ValueError("respuesta ilegible")

        for _run in range(2):
            self._query(['token de prueba'] * 20, answer)
        self.assertEqual(good.mapped('state_tributacion'), ['aceptado', 'aceptado'])
