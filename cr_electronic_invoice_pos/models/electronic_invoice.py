import base64
import logging
import psycopg2
from odoo import models, fields, api, _
from odoo.exceptions import AccessError, UserError
from odoo.addons.cr_electronic_invoice.models import api_facturae
from odoo.addons.cr_electronic_invoice.models.account_move import (
    EINVOICE_IN_PROCESS_STATES,
    MAX_SEND_ATTEMPTS,
    REFERENCE_DOCUMENT_CODES,
)
from markupsafe import Markup
from xml.sax.saxutils import escape
import datetime
import pytz
from threading import Lock
lock = Lock()

_logger = logging.getLogger(__name__)

# what Hacienda answered or was never asked: it does not have the sale under that key
NOT_DECLARED_STATES = ('rechazado', 'rejected', 'no_aplica')
EINVOICE_ISSUE_ACTIVITY = 'cr_electronic_invoice_pos.mail_activity_einvoice_issue_pos'


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    payment_method_id = fields.Many2one(
        "payment.methods", string="Payment Methods")


class PosConfig(models.Model):
    _inherit = 'pos.config'
    sucursal = fields.Integer(string="Branch", default="1")
    terminal = fields.Integer(help="Terminal number", default="1")
    """
        TODO: Cambiar formado de estos campos conforme al siguiente patron [a-z_][a-z0-9_]{2,59}$
        Se podría hacer un prehook en donde se busque en la BD si estan estos campos FE_sequence_id y pasarlo al
        formato fe_sequence_id, nc_sequence_id, te_sequence_id
    """
    FE_sequence_id = fields.Many2one("ir.sequence", string="Electronic Invoice Sequence")
    NC_sequence_id = fields.Many2one(
        "ir.sequence",
        oldname='return_sequence_id',
        string="Electronic Credit Note Sequence")
    TE_sequence_id = fields.Many2one("ir.sequence", string="Electronic Ticket Sequence")

    # field of the config, code of the document (receipt type of the Hacienda schema), name of the sequence
    SEQUENCE_KINDS = (
        ('FE_sequence_id', 'FE', '01', 'Secuencia de Factura Electrónica POS: '),
        ('NC_sequence_id', 'NC', '03', 'Secuencia de Nota Crédito Electrónica POS: '),
        ('TE_sequence_id', 'TE', '04', 'Secuencia de Tiquete Electrónico POS: '),
    )

    def create_sequences(self):
        """Creates the electronic sequences of the till that it does not have yet."""
        for config in self:
            if not config.journal_id:
                continue
            inv_cedula = config.journal_id.company_id.vat
            if not inv_cedula:
                raise UserError(self.env._('You must configure the identification on the company'))
            inv_cedula = str(inv_cedula).zfill(12)
            sucursal = str(config.sucursal).zfill(3)
            terminal = str(config.terminal).zfill(5)
            for field_name, kind, tipo_doc, name in self.SEQUENCE_KINDS:
                if config[field_name]:
                    continue
                config[field_name] = self.env['ir.sequence'].sudo().create({
                    'name': name + config.name,
                    'code': f'sequence.pos.{kind}.{config.id}',
                    'prefix': '506%(day)s%(month)s%(y)s' + inv_cedula + sucursal + terminal + tipo_doc,
                    'suffix': "1%(h12)s%(day)s%(month)s%(y)s",
                    'padding': 10,
                }).id


class PosOrder(models.Model):
    _name = "pos.order"
    _inherit = ["pos.order", "mail.thread", "mail.activity.mixin"]

    def action_invoice_sent(self):
        email_template = self.env.ref(
            'cr_electronic_invoice_pos.email_template_pos_invoice', False)
        attachment = self.env['ir.attachment'].search([
            ('res_model', '=', 'pos.order'),
            ('res_id', '=', self.id),
            ('res_field', '=', 'xml_comprobante')
            ], limit=1)
        attachment.name = self.fname_xml_comprobante
        # attachment.datas_fname = self.fname_xml_comprobante
        attachment_resp = self.env['ir.attachment'].search([
            ('res_model', '=', 'pos.order'),
            ('res_id', '=', self.id),
            ('res_field', '=', 'xml_respuesta_tributacion')
            ], limit=1)
        attachment_resp.name = self.fname_xml_respuesta_tributacion
        # attachment_resp.datas_fname = self.fname_xml_respuesta_tributacion
        email_template.attachment_ids = [
            (6, 0, [attachment.id, attachment_resp.id])]
        email_template.with_context(
            type='binary',
            default_type='binary').send_mail(self.id, raise_exception=False, force_send=True)
        email_template.attachment_ids = [(5)]

    def sequence_number_sync(self, vals):
        tipo_documento = vals.get('tipo_documento', False)
        sequence = vals.get('sequence', False)
        sequence = int(sequence) if sequence else False
        if vals.get('session_id') and sequence:
            session = self.env['pos.session'].sudo().browse(vals['session_id'])
            if tipo_documento == 'FE' and sequence >= session.config_id.FE_sequence_id.number_next_actual:
                session.config_id.FE_sequence_id.number_next_actual = sequence + 1
            elif tipo_documento == 'TE' and sequence >= session.config_id.TE_sequence_id.number_next_actual:
                session.config_id.TE_sequence_id.number_next_actual = sequence + 1

    def _order_fields(self, ui_order):
        vals = super()._order_fields(ui_order)
        vals['tipo_documento'] = ui_order.get('tipo_documento')
        vals['sequence'] = ui_order.get('sequence')
        vals['number_electronic'] = ui_order.get('number_electronic')
        return vals

    number_electronic = fields.Char(
        string="Electronic Number", copy=False, index=True)
    date_issuance = fields.Char(
        string="Issue date", copy=False)
    state_tributacion = fields.Selection([
        ('aceptado', 'Accepted'),
        ('rechazado', 'Rejected'),
        ('rejected', 'Rejected2'),
        ('no_encontrado', 'Not found'),
        ('no_aplica', 'No apply'),
        ('recibido', 'Received'),
        ('firma_invalida', 'Invalid Sign'),
        ('error', 'Error'),
        ('procesando', 'Procesing')
        ], 'FE State', copy=False)

    reference_code_id = fields.Many2one(
        "reference.code", string="Reference code")
    pos_order_id = fields.Many2one(
        "pos.order", string="Reference document", copy=False)
    xml_respuesta_tributacion = fields.Binary(
        string="Taxation XML response", copy=False, attachment=True)
    fname_xml_respuesta_tributacion = fields.Char(
        string="Taxation XML response filename", copy=False)
    xml_comprobante = fields.Binary(
        string="XML receipt", copy=False, attachment=True)
    fname_xml_comprobante = fields.Char(
        string="XML receipt filename", copy=False)
    state_email = fields.Selection([('no_email', 'Without email'), (
        'sent', 'Sent'), ('fe_error', 'Error FE')], 'Email state', copy=False)
    error_count = fields.Integer(
        string="Amount of errors", default="0")
    einvoice_checked_at = fields.Datetime(copy=False, readonly=True)  # last status query
    tipo_documento = fields.Selection(
        oldname='doc_type',
        selection=[
            ('FE', 'Electronic Invoice'),
            ('TE', 'Electronic Ticket'),
            ('NC', 'Electronic Credit Note')
            ],
        string="Receipt Type",
        default='FE',
        help='Show document type in concordance with Ministerio de Hacienda classification')

    sequence = fields.Char(string='Consecutive', readonly=True, )

    economic_activity_id = fields.Many2one("economic.activity", string="Economic Activity", )

    _number_electronic_uniq = models.Constraint(
        'unique (number_electronic)',
        "La clave de comprobante debe ser única",
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            number_electronic = vals.get('number_electronic', False)
            if vals.get('pos_order_id', False):
                vals['number_electronic'] = '/'
            elif number_electronic:
                self.sequence_number_sync(vals)
                if self.env['pos.order'].search([('number_electronic', 'like', number_electronic[21:41])]):
                    vals['number_electronic'] = self.env['ir.sequence'].next_by_code(
                        'pos.order.recovery')
        return super().create(vals_list)

    def _cr_issues_electronic_documents(self):
        """A company of another country, or with the electronic invoicing disabled, takes no key and needs neither
        sequences nor identification to sell."""
        self.ensure_one()
        company = self.company_id
        return company.country_id.code == 'CR' and company.frm_ws_ambiente not in (False, 'disabled')

    def action_pos_order_paid(self):
        without_key = returns = self.env['pos.order']
        for order in self:
            config = order.session_id.config_id
            if order._cr_issues_electronic_documents() and order._cr_refer_return_to_sale():
                returns |= order
            elif not order._cr_issues_electronic_documents():
                if order.number_electronic == '/':
                    order.number_electronic = False  # the placeholder of create(): it must stay unique
            elif order.pos_order_id:
                # credit note of another order
                config.sudo().create_sequences()
                if order.tipo_documento == 'FE':
                    order.number_electronic = config.FE_sequence_id.next_by_id()
                elif order.tipo_documento == 'TE':
                    order.number_electronic = config.TE_sequence_id.next_by_id()
                else:
                    order.tipo_documento = 'NC'
                    order.number_electronic = config.NC_sequence_id.next_by_id()
                order.sequence = order.number_electronic[21:41]
            elif not order.number_electronic and order.amount_total >= 0:
                # a return made on the standard till is not a ticket nor an invoice: it takes no key
                without_key |= order
        result = super().action_pos_order_paid()
        # A sale made on the standard till: nothing in its screen gives the key, it is given here, once the order is
        # paid (a consecutive taken before the payment is validated would leave a gap when that fails). The
        # sequences of a new till are created now (with a clear error when the company has no identification)
        # instead of leaving a paid order with no key that never reaches Hacienda.
        for order in returns.filtered(lambda o: o.state in ('paid', 'done')):
            config = order.session_id.config_id
            config.sudo().create_sequences()
            order.number_electronic = config.NC_sequence_id.next_by_id()
            order.sequence = order.number_electronic[21:41]
        for order in without_key.filtered(lambda o: o.state in ('paid', 'done')):
            config = order.session_id.config_id
            config.sudo().create_sequences()
            # an invoice for a customer with identification, a ticket for the rest
            order.tipo_documento = 'FE' if order.partner_id.vat else 'TE'
            sequence = config.FE_sequence_id if order.tipo_documento == 'FE' else config.TE_sequence_id
            order.number_electronic = sequence.next_by_id()
            order.sequence = order.number_electronic[21:41]
        return result

    def _cr_declared_document(self):
        """Where the key Hacienda knows this sale by is: the order or, when Hacienda rejected that one, its invoice
        confirmed again under a key of its own."""
        self.ensure_one()
        invoice = self.account_move
        if (self.state_tributacion in NOT_DECLARED_STATES and len(invoice.number_electronic or '') == 50
                and invoice.state_tributacion not in NOT_DECLARED_STATES):
            return invoice
        return self

    def _cr_refer_return_to_sale(self):
        """A return made on the standard till only links the sale through its lines. When that sale has a key, the
        return is its credit note: 01 «Anula documento de referencia» if it gives the whole sale back, else 06
        «Devolución de mercancía». Left alone: a return mixed with a new sale or that gives back several sales (one
        note cannot say it), a sale Hacienda does not have, and a return whose invoice is itself the electronic
        credit note. Returns whether the order is now a credit note, which takes its key once paid."""
        self.ensure_one()
        sale = self.refunded_order_id
        document = sale and sale._cr_declared_document()
        if (self.pos_order_id or self.number_electronic or not document
                or len(document.number_electronic or '') != 50
                or document.state_tributacion in NOT_DECLARED_STATES
                # the point of sale posts its invoices without a key, unless another module makes them electronic
                or self.to_invoice and document == sale and sale.account_move.number_electronic
                or self.currency_id.compare_amounts(self.amount_total, 0) >= 0
                or any(line.qty > 0 or line.refunded_orderline_id.order_id != sale for line in self.lines)):
            return False
        whole = not self.currency_id.compare_amounts(-self.amount_total, sale.amount_total)
        code = self.reference_code_id or self.env.ref(
            'cr_electronic_invoice.ReferenceCode_1' if whole else 'cr_electronic_invoice.ReferenceCode_6')
        vals = {'pos_order_id': sale.id, 'reference_code_id': code.id, 'tipo_documento': 'NC'}
        # the note of an invoice goes to the customer of that invoice, whoever the till says
        if document.number_electronic[29:31] == '01' and document.partner_id:
            vals['partner_id'] = document.partner_id.id
        self.write(vals)
        return True

    def _prepare_invoice_vals(self):
        return self._cr_refund_reference(super()._prepare_invoice_vals())

    def _cr_refund_reference(self, vals):
        """Odoo invoices the refund of an invoiced order as a credit note that only links the invoice it reverses
        (reversed_entry_id): it also needs the reference Hacienda reads (InformacionReferencia), or it is rejected.
        The order's own reference code when it has one, else 06 «Devolución de mercancía», a return of goods.
        Only a credit note: Odoo also links the reversed invoice when an exchange (a return and a dearer purchase in
        one order) comes out positive, but that is invoiced as an out_invoice and stays a plain invoice.
        Only when the reversed document is one Hacienda can refer to (FE, TE...): a note of a non-electronic
        document would go out as an NC without InformacionReferencia (the Point of Sale posts with _post, without
        action_post's «Incomplete reference data» check) and be rejected, so it is left as Odoo makes it."""
        reversed_move = self.env['account.move'].browse(vals.get('reversed_entry_id'))
        if (not reversed_move or vals.get('move_type') != 'out_refund'
                or reversed_move.tipo_documento not in REFERENCE_DOCUMENT_CODES):
            return vals
        code = self[:1].reference_code_id or self.env.ref('cr_electronic_invoice.ReferenceCode_6')
        return {**vals, **reversed_move._cr_reversal_reference_vals(code), 'tipo_documento': 'NC'}

    def refund(self):
        """Create a copy of order  for refund order"""
        pos_order = self.env['pos.order']
        reference_code_id = self.env['reference.code'].search(
            [('code', '=', '01')], limit=1)
        current_session = self.env['pos.session'].search([
            ('state', '!=', 'closed'),
            ('user_id', '=', self.env.uid),
            ('name', 'not like', 'RESCUE')
            ], limit=1)
        if not current_session:
            raise UserError(
                _('To return product(s), you need to open a session that will be used to register the refund.'))
        for order in self:
            if order.tipo_documento in ('FE', 'TE'):
                tipo_documento = 'NC'
                referenced_order = order.id
            elif order.partner_id and order.partner_id.vat:
                tipo_documento = 'FE'
                referenced_order = order.pos_order_id and order.pos_order_id.id or order.id
            else:
                tipo_documento = 'TE'
                referenced_order = order.pos_order_id and order.pos_order_id.id or order.id

            clone = order.copy({
                'name': order.name + (tipo_documento == 'NC' and _(' REFUND') or ''),
                'session_id': current_session.id,
                'date_order': fields.Datetime.now(),
                'pos_order_id': referenced_order,
                'reference_code_id': reference_code_id.id,
                'tipo_documento': tipo_documento,
                'pos_reference': order.pos_reference,
                'lines': False,
                'amount_tax': -order.amount_tax,
                'amount_total': -order.amount_total,
                'amount_paid': 0,
            })

            pos_order += clone
        return {
            'name': _('Return Products'),
            'view_type': 'form',
            'view_mode': 'form',
            'res_model': 'pos.order',
            'res_id': pos_order.ids[0],
            'view_id': False,
            'context': self.env.context,
            'type': 'ir.actions.act_window',
            'target': 'current',
        }

    def _consultahacienda_pos(self, max_orders=10):
        pos_orders = self.env['pos.order'].search([
            ('state', 'in', ('paid', 'done', 'invoiced')),
            ('number_electronic', '!=', False),
            ('state_tributacion', 'in', ('recibido', 'procesando'))
            ], order='einvoice_checked_at asc nulls first, id', limit=max_orders)
        total_orders = len(pos_orders)
        current_order = 0
        _logger.info(
            'E-INV CR - Consulta Hacienda - POS Orders to check: %s', total_orders)
        unreachable = self.env['res.company']
        for doc in pos_orders:
            # to the back of the queue, whatever the query does: one that always fails cannot keep a place
            doc.einvoice_checked_at = fields.Datetime.now()
            self.env['ir.cron']._commit_progress()
            company = doc.company_id
            if company.frm_ws_ambiente == 'disabled' or company in unreachable:
                continue
            current_order += 1
            _logger.info(
                'E-INV CR - Consulta Hacienda - POS Order %s / %s', current_order, total_orders)
            try:
                with self.env.cr.savepoint():
                    if not doc._cr_query_hacienda():
                        unreachable |= company  # the rest of its orders wait for the next run
            except (psycopg2.Error, UserError):
                # UserError includes HaciendaUnavailable, which _cr_query_hacienda handles itself for the token
                raise  # the database or the credentials, not the order: the cron run fails and is seen
            except Exception:
                _logger.exception('E-INV CR - %s could not be queried', doc.number_electronic)
            # what was answered stays, whatever happens to the next order: its mail has already left
            self.env['ir.cron']._commit_progress(1)
        _logger.info('E-INV CR - Consulta Hacienda POS - Finalizad Exitosamente')

    def _cr_query_hacienda(self):
        """Ask Hacienda about this order. Return False if it answers nothing for the company."""
        self.ensure_one()
        doc = self
        try:
            token_m_h = api_facturae.get_token_hacienda(doc, doc.company_id.frm_ws_ambiente)
        except api_facturae.HaciendaUnavailable as error:
            _logger.warning('E-INV CR - Consulta Hacienda - no token: %s', error)
            return False
        if doc.number_electronic and len(doc.number_electronic) == 50:
            response_json = api_facturae.consulta_clave(
                doc.number_electronic, token_m_h, doc.company_id.frm_ws_ambiente)

            status = response_json['status']
            if status == 200:
                estado_m_h = response_json.get('ind-estado')
            elif status == 400:
                estado_m_h = None  # not listed: a document just sent takes a while to show up
                _logger.warning('E-INV CR - Documento:%s no encontrado en Hacienda', doc.number_electronic)
            elif status in api_facturae.QUERY_NOT_ANSWERED:
                return True  # nothing about this order: the others are still checked
            else:
                _logger.error(
                    'E-INV CR - Error inesperado en Consulta Hacienda - Abortando')
                return False
            if not estado_m_h and status == 200:
                # an answer without "ind-estado" says nothing about the order: it keeps its state for the next run
                _logger.warning('E-INV CR - Consulta Hacienda - answer without state for %s', doc.number_electronic)
                return True
            if not estado_m_h or estado_m_h in EINVOICE_IN_PROCESS_STATES:
                doc._cr_still_in_process()
            elif estado_m_h == 'aceptado':
                doc.state_tributacion = estado_m_h
                doc.fname_xml_respuesta_tributacion = 'AHC_' + doc.number_electronic + '.xml'
                doc.xml_respuesta_tributacion = response_json.get('respuesta-xml')
                try:
                    with self.env.cr.savepoint():
                        doc._cr_mail_accepted()
                except psycopg2.Error:
                    raise
                except Exception:
                    # without state_email the resend cron takes it
                    _logger.exception('E-INV CR - %s was accepted; its mail failed', doc.number_electronic)
            elif estado_m_h == 'firma_invalida':
                if doc.error_count > 10:
                    doc.state_tributacion = estado_m_h
                    doc.fname_xml_respuesta_tributacion = 'AHC_' + doc.number_electronic + '.xml'
                    doc.xml_respuesta_tributacion = response_json.get('respuesta-xml')
                    doc.state_email = 'fe_error'
                    _logger.error('E-INV CR - Email no enviado - factura rechazada')
                else:
                    doc.error_count += 1
                    doc.state_tributacion = 'procesando'
            elif estado_m_h in ('rechazado', 'rejected'):
                doc.state_tributacion = estado_m_h
                doc.fname_xml_respuesta_tributacion = 'AHC_' + doc.number_electronic + '.xml'
                doc.xml_respuesta_tributacion = response_json.get('respuesta-xml')
                doc.state_email = 'fe_error'
                _logger.error('E-INV CR - Email no enviado - factura rechazada')
            elif estado_m_h == 'error':
                doc.state_tributacion = estado_m_h
                doc.state_email = 'fe_error'
            else:
                if doc.error_count > 10:
                    doc.state_tributacion = 'error'
                elif doc.error_count < 4:
                    doc.error_count += 1
                    doc.state_tributacion = 'procesando'
                else:
                    doc.error_count += 1
                    doc.state_tributacion = ''
                _logger.error(
                    'E-INV CR - Consulta Hacienda - POS Order no encontrada: %s', doc.number_electronic)
        else:
            doc.state_tributacion = 'error'
            _logger.error(
                'E-INV CR - POS Order %s - x Number Electronic: %s formato incorrecto',
                doc.name, doc.number_electronic)
        return True

    def _cr_still_in_process(self):
        """No final answer yet: keep asking, and after too many times leave it for someone to look at."""
        self.ensure_one()
        if self.error_count >= MAX_SEND_ATTEMPTS:
            self._cr_einvoice_fail(_('Hacienda gave no final answer for the document after %(count)s checks.',
                                     count=self.error_count))
        else:
            self.error_count += 1

    def _cr_mail_accepted(self):
        doc = self
        if doc.partner_id and doc.partner_id.email:
            email_template = self.env.ref('cr_electronic_invoice_pos.email_template_pos_invoice', False)
            attachment = self.env['ir.attachment'].search([
                ('res_model', '=', 'pos.order'),
                ('res_id', '=', doc.id),
                ('res_field', '=', 'xml_comprobante')
                ], limit=1)
            attachment.name = doc.fname_xml_comprobante
            # attachment.datas_fname = doc.fname_xml_comprobante
            attachment.mimetype = 'text/xml'
            attachment_resp = self.env['ir.attachment'].search([
                ('res_model', '=', 'pos.order'),
                ('res_id', '=', doc.id),
                ('res_field', '=', 'xml_respuesta_tributacion')
                ], limit=1)
            attachment_resp.name = doc.fname_xml_respuesta_tributacion
            # attachment_resp.datas_fname = doc.fname_xml_respuesta_tributacion
            attachment_resp.mimetype = 'text/xml'
            email_template.attachment_ids = [
                (6, 0, [attachment.id, attachment_resp.id])]
            email_template.with_context(
                type='binary',
                default_type='binary').send_mail(
                    doc.id,
                    raise_exception=False,
                    force_send=True)
            email_template.attachment_ids = [(5, 0, 0)]
            doc.state_email = 'sent'
        else:
            doc.state_email = 'no_email'
            _logger.info('E-INV CR - Email no enviado - cliente no definido')

    def _reenviacorreos_pos(self, max_orders=1):
        pos_orders = self.env['pos.order'].search([
            ('state', 'in', ('paid', 'done', 'invoiced')),
            ('date_order', '>=', '2018-09-01'),
            ('number_electronic', '!=', False),
            ('state_email', '=', False),
            ('state_tributacion', '=', 'aceptado')
            ], limit=max_orders)
        total_orders = len(pos_orders)
        current_order = 0
        _logger.info(
            'E-INV CR - Reenvia Correos- POS Orders to send: %s', total_orders)
        for doc in pos_orders:
            current_order += 1
            _logger.info('E-INV CR - Reenvia Correos- POS Order %s - %s / %s', doc.name, current_order, total_orders)
            if doc.partner_id.email and doc.state_tributacion == 'aceptado':
                comprobante = self.env['ir.attachment'].search([
                    ('res_model', '=', 'pos.order'),
                    ('res_id', '=', doc.id),
                    ('res_field', '=', 'xml_comprobante')
                    ], limit=1)
                if not comprobante:
                    _logger.error('E-INV CR - Email no enviado - tiquete sin xml')
                    continue
                try:
                    comprobante.name = doc.fname_xml_comprobante
                except Exception:
                    comprobante.name = 'FE_'+doc.number_electronic+'.xml'
                # comprobante.datas_fname = comprobante.name
                respuesta = self.env['ir.attachment'].search([
                    ('res_model', '=', 'pos.order'),
                    ('res_id', '=', doc.id),
                    ('res_field', '=', 'xml_respuesta_tributacion')
                    ], limit=1)
                respuesta.name = doc.fname_xml_respuesta_tributacion
                # respuesta.datas_fname = doc.fname_xml_respuesta_tributacion
                email_template = self.env.ref(
                    'cr_electronic_invoice_pos.email_template_pos_invoice', False)
                email_template.attachment_ids = [
                    (6, 0, [comprobante.id, respuesta.id])]
                email_template.with_context(
                    type='binary',
                    default_type='binary').send_mail(
                        doc.id,
                        raise_exception=False,
                        force_send=True)
                doc.state_email = 'sent'
            elif doc.state_tributacion in ('rechazado', 'rejected'):
                doc.state_email = 'fe_error'
                _logger.error('E-INV CR - Email no enviado - factura rechazada')
            else:
                doc.state_email = 'no_email'
                _logger.info('E-INV CR - Email no enviado - cuenta no definida')
        _logger.info('E-INV CR - Reenvia Correos - Finalizado')

    def _validahacienda_pos(self, max_orders=10, no_partner=True):
        pos_orders = self.env['pos.order'].search([('state', 'in', ('paid', 'done', 'invoiced')),
                                                   '|', (no_partner, '=', True),
                                                   '&', ('partner_id', '!=', False), ('partner_id.vat', '!=', False),
                                                   ('tipo_documento', 'in', ('TE', 'FE', 'NC')),
                                                   ('state_tributacion', '=', False)
                                                   ], order="date_order, id", limit=max_orders)
        _logger.info('E-INV CR - Valida Hacienda - POS Orders to check: %s', len(pos_orders))
        unreachable = self.env['res.company']
        certificate_errors = {}
        for order in pos_orders:
            company = order.company_id
            if company in unreachable:
                continue  # Hacienda did not answer: the rest of its orders wait for the next run
            if not order.xml_comprobante and company.frm_ws_ambiente != 'disabled':
                if company not in certificate_errors:
                    certificate_errors[company] = self._cr_certificate_error(company)
                    if certificate_errors[company]:
                        order._cr_certificate_alert(certificate_errors[company])
                if certificate_errors[company]:
                    continue  # nothing is wrong with the order: it stays in the queue
            try:
                with self.env.cr.savepoint():
                    unreachable |= order._cr_send_to_hacienda()
            except psycopg2.Error:
                raise  # the database, not the order: the whole run is tried again
            except Exception as error:
                # one document that cannot be made does not stop the others
                _logger.exception('E-INV CR - %s could not be made', order.number_electronic)
                order._cr_einvoice_fail(_('The electronic document could not be made: %s', error))
        _logger.info('E-INV CR 014 - Valida Hacienda POS- Finalizado Exitosamente')

    def _cr_certificate_error(self, company):
        """Why nothing can be signed for the company, or False."""
        try:
            api_facturae.p12_expiration_date(company.sudo().signature, company.sudo().frm_pin)
        except Exception as error:
            _logger.error('E-INV CR - %s cannot sign: %s', company.name, error)
            return str(error) or type(error).__name__
        return False

    def _cr_certificate_alert(self, error):
        """Tell the company once, on its oldest waiting order, that nothing can be signed."""
        self.ensure_one()
        subject = _('The electronic documents cannot be signed')
        if not self.message_ids.filtered(lambda message: message.subject == subject):
            self.message_post(subject=subject, body=_('Check the certificate and the PIN of the company: %s', error))
            self._cr_einvoice_alert()

    def _cr_send_to_hacienda(self):
        """Sign and send each order. Return the companies for which Hacienda did not answer."""
        unreachable = self.env['res.company']
        for doc in self:
            _logger.info('E-INV CR - Valida Hacienda - POS Order: "%s"', doc.number_electronic)
            doc_name = doc.number_electronic
            if not doc_name or not doc_name.isalnum() or doc.company_id.frm_ws_ambiente == 'disabled':
                _logger.error(
                    'E-INV CR - Valida Hacienda - skipped Invoice %s', doc_name)
                doc.state_tributacion = 'no_aplica'
                continue
            now_utc = datetime.datetime.now(pytz.timezone('UTC'))
            now_cr = now_utc.astimezone(pytz.timezone('America/Costa_Rica'))
            dia = doc_name[3:5]  # '%02d' % now_cr.day,
            mes = doc_name[5:7]  # '%02d' % now_cr.month,
            anno = doc_name[7:9]  # str(now_cr.year)[2:4],
            date_cr = now_cr.strftime("20"+anno+"-"+mes+"-"+dia+"T%H:%M:%S-06:00")
            doc.name = doc.number_electronic[21:41]
            if not doc.xml_comprobante:
                numero_documento_referencia = False
                fecha_emision_referencia = False
                codigo_referencia = False
                razon_referencia = False
                invoice_comments = False
                tipo_documento_referencia = False
                no_cabys_code = False

                if not doc.pos_order_id:
                    if doc.amount_total < 0:
                        doc.state_tributacion = 'error'
                        _logger.error(
                            'E-INV CR - Error documento %s tiene monto negativo pero no tiene documento referencia',
                            doc.number_electronic)
                        continue
                else:
                    referred = doc.pos_order_id._cr_declared_document()
                    if len(referred.number_electronic or '') != 50:
                        # one document that cannot be made does not stop the others
                        doc.state_tributacion = 'error'
                        doc.message_post(subject=_('Error'), body=_('The sale this note returns has no key.'))
                        continue
                    if doc.amount_total >= 0:
                        _logger.error(
                            'E-INV CR - Valida Hacienda - skipped Invoice %s', doc_name)
                        doc.state_tributacion = 'no_aplica'
                        continue
                        # doc.tipo_documento = 'ND'
                        # razon_referencia = 'Reemplaza Factura'
                    else:
                        doc.tipo_documento = 'NC'
                        razon_referencia = 'nota credito'

                    tipo_documento_referencia = referred.number_electronic[29:31]
                    numero_documento_referencia = referred.number_electronic
                    # a sale that has not been sent has no issue date yet: the one of its key
                    key = numero_documento_referencia
                    fecha_emision_referencia = referred.date_issuance or (
                        f'20{key[7:9]}-{key[5:7]}-{key[3:5]}T00:00:00-06:00')
                    codigo_referencia = doc.reference_code_id.code
                sale_conditions = '01'  # Contado !!   doc.sale_conditions_id.sequence,
                currency_rate = 1
                # Generamos las líneas de la factura
                lines = dict({})
                otros_cargos = dict({})
                otros_cargos_id = 0
                line_number = 0
                total_servicio_gravado = 0.0
                total_servicio_exento = 0.0
                total_servicio_exonerado = 0.0
                total_mercaderia_gravado = 0.0
                total_mercaderia_exento = 0.0
                total_mercaderia_exonerado = 0.0
                total_descuento = 0.0
                total_impuestos = 0.0
                base_subtotal = 0.0
                total_otros_cargos = 0.0
                total_iva_devuelto = 0.0
                for line in doc.lines:
                    line_number += 1
                    price = line.price_unit  # * (1 - line.discount / 100.0)
                    qty = abs(line.qty)

                    if not qty:
                        continue
                    fpos = line.order_id.fiscal_position_id
                    tax_ids = fpos.map_tax(line.tax_ids) if fpos else line.tax_ids
                    line_taxes = tax_ids.compute_all(
                        price,
                        line.order_id.pricelist_id.currency_id,
                        1,
                        product=line.product_id,
                        partner=line.order_id.partner_id)
                    if line.discount != 100:
                        price_unit = round(line_taxes['total_excluded'], 5)
                    else:
                        price_unit = 0
                    base_line = abs(round(price_unit * qty, 5))
                    descuento = line.discount and round(price_unit * qty * line.discount / 100.0, 5) or 0.0
                    subtotal_line = abs(
                        round(price_unit * qty * (1 - line.discount / 100.0), 5))
                    dline = {
                        "cantidad": qty,
                        "unidadMedida": line.product_id and line.product_id.uom_id.code or 'Sp',
                        "detalle": escape(line.product_id.name[:159]),
                        "precioUnitario": price_unit,
                        "montoTotal": base_line,
                        "subtotal": subtotal_line,
                    }

                    if line.product_id.cabys_code:
                        dline["codigoCabys"] = line.product_id.cabys_code
                    elif line.product_id.categ_id and line.product_id.categ_id.cabys_code:
                        dline["codigoCabys"] = line.product_id.categ_id.cabys_code
                    else:
                        no_cabys_code = 'Aviso!.\nLinea sin código CABYS: %s' % line.product_id.name
                        continue

                    if line.discount and price_unit > 0:
                        total_descuento += descuento
                        dline["montoDescuento"] = descuento
                        dline["naturalezaDescuento"] = 'Descuento Comercial'

                    taxes = dict({})
                    _line_tax = 0.0
                    if tax_ids:
                        tax_index = 0
                        taxes_lookup = {}
                        for i in tax_ids:
                            taxes_lookup[i.id] = {
                                'tax_code': i.tax_code,
                                'tarifa': i.amount,
                                'iva_tax_desc': i.iva_tax_desc,
                                'iva_tax_code': i.iva_tax_code
                            }
                        for i in line_taxes['taxes']:
                            if taxes_lookup[i['id']]['tax_code'] == 'service':
                                total_otros_cargos += round(abs(i['amount'] * qty), 5)
                            elif taxes_lookup[i['id']]['tax_code'] != '00':
                                tax_index += 1
                                product_amount = round(i['base'] * qty)
                                tax_amount = round(
                                    (product_amount - descuento) * taxes_lookup[i['id']]['tarifa'] / 100,
                                    5)
                                _line_tax += tax_amount
                                taxes[tax_index] = {
                                    'codigo': taxes_lookup[i['id']]['tax_code'],
                                    'tarifa': taxes_lookup[i['id']]['tarifa'],
                                    'monto': tax_amount,
                                    'iva_tax_desc': taxes_lookup[i['id']]['iva_tax_desc'],
                                    'iva_tax_code': taxes_lookup[i['id']]['iva_tax_code'],
                                }
                    dline["impuesto"] = taxes
                    dline["impuestoNeto"] = _line_tax
                    if line.product_id and line.product_id.type == 'service':
                        if taxes:
                            total_servicio_gravado += base_line
                            total_impuestos += _line_tax
                        else:
                            total_servicio_exento += base_line
                    else:
                        if taxes:
                            total_mercaderia_gravado += base_line
                            total_impuestos += _line_tax
                        else:
                            total_mercaderia_exento += base_line
                    base_subtotal += subtotal_line
                    dline["montoTotalLinea"] = round(subtotal_line + _line_tax, 5)
                    lines[line_number] = dline
                if no_cabys_code and doc.tipo_documento != 'NC':  # CAByS is not required for financial NCs
                    doc.state_tributacion = 'error'
                    doc.message_post(
                        subject=_('Error'),
                        body=no_cabys_code)
                    continue

                if total_otros_cargos:
                    total_otros_cargos = round(total_otros_cargos, 5)
                    otros_cargos_id = 1
                    otros_cargos[otros_cargos_id] = {'TipoDocumento': '06',
                                                     'Detalle': escape('Servicio salon 10%'),
                                                     'MontoCargo': total_otros_cargos}
                doc.date_issuance = date_cr
                invoice_comments = ''
                doc.economic_activity_id = doc.company_id.activity_id
                xml_string_builder = api_facturae.gen_xml_v4_4(
                    doc, sale_conditions, round(total_servicio_gravado, 5),
                    round(total_servicio_exento, 5), total_servicio_exonerado,
                    round(total_mercaderia_gravado, 5), round(total_mercaderia_exento, 5),
                    total_mercaderia_exonerado, total_otros_cargos, total_iva_devuelto, base_subtotal,
                    total_impuestos, total_descuento, lines,
                    otros_cargos, currency_rate, invoice_comments,
                    tipo_documento_referencia, numero_documento_referencia,
                    fecha_emision_referencia, codigo_referencia, razon_referencia)
                xml_to_sign = str(xml_string_builder)
                xml_firmado = api_facturae.sign_xml(
                    doc.company_id.sudo().signature, doc.company_id.sudo().frm_pin, xml_to_sign)
                doc.fname_xml_comprobante = doc.tipo_documento + '_' + doc_name + '.xml'
                doc.xml_comprobante = base64.b64encode(xml_firmado)
                _logger.info('E-INV CR - SIGNED XML:%s', doc.fname_xml_comprobante)

            else:
                xml_firmado = doc.xml_comprobante
            try:
                token_m_h = api_facturae.get_token_hacienda(doc, doc.company_id.frm_ws_ambiente)
                response_json = api_facturae.send_xml_fe(
                    doc, token_m_h, date_cr, xml_firmado, doc.company_id.frm_ws_ambiente)
            except Exception as error:
                # the signed XML stays: if Hacienda did get it, the next send is answered as already received
                doc._cr_send_failed(error)
                if isinstance(error, api_facturae.HaciendaUnavailable):
                    unreachable |= doc.company_id
                continue
            response_status = response_json.get('status')
            response_text = response_json.get('text')
            if 200 <= response_status <= 299:
                doc.write({'state_tributacion': 'procesando', 'error_count': 0})
            else:
                if response_text.find('ya fue recibido anteriormente') != -1:
                    doc.write({'state_tributacion': 'procesando', 'error_count': 0})
                    doc.message_post(
                        subject=_('Error'), body=_('Ya recibido anteriormente, se pasa a consultar'))
                elif doc.error_count > 10:
                    doc.message_post(subject=_('Error'), body=response_text)
                    doc.state_tributacion = 'error'
                    _logger.error('E-INV CR - Invoice: %s  Status: %s Error sending XML: %s',
                                  doc.name, response_status, response_text)
                else:
                    doc.error_count += 1
                    doc.state_tributacion = 'procesando'
                    doc.message_post(subject=_('Error'), body=response_text)
                    _logger.error('E-INV CR - Invoice: %s  Status: %s Error sending XML: %s',
                                  doc.name, response_status, response_text)
        return unreachable

    def _cr_send_failed(self, error):
        """Hacienda could not be reached: the order stays in the queue, unless it has failed too many times."""
        self.ensure_one()
        self.error_count += 1
        _logger.warning('E-INV CR - %s could not be sent: %s', self.number_electronic, error)
        if self.error_count >= MAX_SEND_ATTEMPTS:
            self._cr_einvoice_fail(_('The document could not be sent after %(count)s attempts: %(error)s',
                                     count=self.error_count, error=error))
        else:
            self.state_tributacion = False

    def _cr_einvoice_fail(self, detail):
        """Leave the order in a state that needs someone (the company is alerted), saying why."""
        self.ensure_one()
        self.message_post(subject=_('Error'), body=detail)
        self.state_tributacion = 'error'

    def action_cr_einvoice_retry(self):
        """Retry Sending, for an order in 'error' once its cause is fixed. The key does not change, and a document
        Hacienda already has is not sent again."""
        api_facturae.check_einvoice_sender(self.env)
        if not self.env.user.has_group('account.group_account_invoice'):
            raise AccessError(_('Only accounting users can send an order to Hacienda again.'))
        for order in self.filtered(lambda o: o.state_tributacion == 'error'):
            if order.xml_comprobante and len(order.number_electronic or '') == 50:
                environment = order.company_id.frm_ws_ambiente
                token = api_facturae.get_token_hacienda(order, environment)
                status = api_facturae.consulta_clave(order.number_electronic, token, environment).get('status')
                if status == 200:
                    order.write({'state_tributacion': 'procesando', 'error_count': 0, 'state_email': False})
                    order.message_post(body=_('Hacienda already has this document: its answer is checked '
                                              'automatically in a few minutes.'))
                    continue
                if status != 400:
                    raise UserError(_('Hacienda could not be queried right now. Try again in a few minutes.'))
                # never received: the XML is made again from the current data, with the same key
                order.message_post(
                    body=_('Sending again. The XML Hacienda did not receive:'),
                    attachments=[(order.fname_xml_comprobante or 'comprobante.xml',
                                  base64.b64decode(order.xml_comprobante))])
                order.write({'xml_comprobante': False, 'fname_xml_comprobante': False})
            order.write({'state_tributacion': False, 'error_count': 0, 'state_email': False})
            order._cr_send_to_hacienda()

    def write(self, vals):
        state = vals.get('state_tributacion')
        failing = self.filtered(lambda o: o.state_tributacion != 'error') if state == 'error' else self.browse()
        res = super().write(vals)
        for order in failing:
            order._cr_einvoice_alert()
        if state == 'aceptado':
            self.activity_feedback([EINVOICE_ISSUE_ACTIVITY])
        return res

    def _cr_einvoice_alert(self):
        """Tell the company an order needs attention: an urgent e-mail and an activity for the responsible user."""
        self.ensure_one()
        company = self.company_id
        user = company.einvoice_issue_user_id
        order = self.with_context(lang=user.lang or company.partner_id.lang or self.env.lang)
        subject = order.env._('URGENT: problem with the electronic document %s', self.number_electronic or self.name)
        todo = order.env._('Open the order, fix the cause and, if it shows it, press "Retry Sending".')
        # each on its own: losing one must not lose the other, nor the state of the order
        for alert in (self._cr_einvoice_alert_email, self._cr_einvoice_alert_activity):
            try:
                with self.env.cr.savepoint():
                    alert(subject, todo)
            except Exception:
                _logger.exception('E-INV CR - could not alert the company about %s', self.number_electronic)

    def _cr_einvoice_alert_email(self, subject, todo):
        email_to = self.company_id.einvoice_issue_email
        if not email_to:
            return
        url = '%s/odoo/pos.order/%s' % (self.get_base_url(), self.id)
        self.env['mail.mail'].sudo().create({
            'subject': subject,
            'body_html': Markup('<p>%s</p><p><a href="%s">%s</a></p>') % (todo, url, self.name),
            'email_to': email_to,
            'email_from': self.company_id.email_formatted or self.env.user.email_formatted,
            'model': self._name,
            'res_id': self.id,
            'auto_delete': True,
        })
        self.env.ref('mail.ir_cron_mail_scheduler_action')._trigger()

    def _cr_einvoice_alert_activity(self, subject, todo):
        user = self.company_id.einvoice_issue_user_id
        activity_type = self.env.ref(EINVOICE_ISSUE_ACTIVITY)
        if user and not self.activity_ids.filtered(lambda a: a.activity_type_id == activity_type):
            self.activity_schedule(EINVOICE_ISSUE_ACTIVITY, summary=subject, note=todo, user_id=user.id)
