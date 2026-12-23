

from collections import defaultdict
from datetime import datetime, timedelta

import phonenumbers
from markupsafe import Markup

from odoo import models, fields, api, _
from odoo.exceptions import AccessError, UserError
from odoo.tools import format_date

from . import api_facturae, fe_enums

# Journal sequence of each document type, by Hacienda's document type code
_JOURNAL_SEQUENCES = (
    ('FE_sequence_id', 'FE'),
    ('ND_sequence_id', 'ND'),
    ('NC_sequence_id', 'NC'),
    ('TE_sequence_id', 'TE'),
    ('FEE_sequence_id', 'FEE'),
)

_TIPOS_CONFIRMACION = (
    # Provides listing of types of comprobante confirmations
    ('CCE_sequence_id', 'account.invoice.supplier.accept.',
     'Supplier invoice acceptance sequence'),
    ('CPCE_sequence_id', 'account.invoice.supplier.partial.',
     'Supplier invoice partial acceptance sequence'),
    ('RCE_sequence_id', 'account.invoice.supplier.reject.',
     'Supplier invoice rejection sequence'),
    ('FEC_sequence_id', 'account.invoice.supplier.reject.',
     'Supplier electronic purchase invoice sequence'),
)


class CompanyElectronic(models.Model):
    _name = 'res.company'
    _inherit = ['res.company', 'mail.thread', ]

    commercial_name = fields.Char()
    registro_fiscal_8707 = fields.Char(
        string="Alcoholic Beverages Fiscal Register (Law 8707)", size=12,
        help="Number of the alcoholic beverages register issued by the Dirección General de Aduanas. "
             "Sent as Registrofiscal8707 in the issuer of the company's electronic documents; Hacienda "
             "requires it when a document invoices CABYS codes of alcoholic beverages. Renewed yearly.")
    legal_name = fields.Char(string="Nombre Legal")
    activity_id = fields.Many2one("economic.activity",
                                  string="Default economic activity",
                                  context={'active_test': False})
    economic_activity_ids = fields.Many2many(
        'economic.activity',
        'economic_activity_company_rel',
        'company_id',
        'activity_id',
        string='Economic Activities',
    )
    # groups='base.group_system': res.company is readable by essentially any
    # internal user (needed for the multi-company switcher), so without this
    # any employee could read/exfiltrate the signing certificate, its PIN,
    # and the Hacienda API password via a plain ORM/RPC read - enough to
    # forge this company's electronic tax documents. The password="True"
    # widget on the form view only masks the UI field, it does nothing
    # against ORM/RPC reads, hence the explicit groups= here.
    signature = fields.Binary(string="Cryptographic Key", groups='base.group_system')
    date_expiration_sign = fields.Datetime(string="Due date", default='1985-08-28 00:00:00')
    range_days = fields.Integer(string='Days range', default=5)
    send_user_ids = fields.Many2many('res.users', 'res_company_res_sendusers_rel', string='Users')
    to_emails = fields.Char(string='Email')
    einvoice_issue_user_id = fields.Many2one(
        'res.users', string="Responsible for Document Problems",
        help="Gets an activity on every electronic document Hacienda rejects or that could not be sent.")
    einvoice_issue_email = fields.Char(
        string="Urgent E-mail for Document Problems",
        help="Address (for example a group) that gets an urgent e-mail for every electronic document Hacienda "
             "rejects or that could not be sent.")

    identification_id = fields.Many2one("identification.type", string="Id Type")
    frm_ws_identificador = fields.Char(string="Electronic invoice user")
    frm_ws_password = fields.Char(string="Electronic invoice password", groups='base.group_system')

    frm_ws_ambiente = fields.Selection(selection=[('disabled', 'Deshabilitado'),
                                                  ('api-stag', 'Pruebas'),
                                                  ('api-prod', 'Producción')],
                                       string="Environment",
                                       required=True,
                                       default='disabled',
                                       help='Es el ambiente en al cual se le está actualizando el certificado. '
                                       'Para el ambiente de calidad (stag), para el ambiente de producción (prod). '
                                       'Requerido.')

    frm_pin = fields.Char(string="Pin", help='Es el pin correspondiente al certificado. Requerido', groups='base.group_system')

    sucursal_MR = fields.Integer(string="Sucursal para secuencias de MRs", default="1")

    terminal_MR = fields.Integer(string="Terminal para secuencias de MRs", default="1")

    CCE_sequence_id = fields.Many2one(
        'ir.sequence',
        string='Secuencia Aceptación',
        help='Secuencia de confirmacion de aceptación de comprobante electrónico. Dejar en blanco '
        'y el sistema automaticamente se lo creará.',
        readonly=False, copy=False,
    )

    CPCE_sequence_id = fields.Many2one(
        'ir.sequence',
        string='Secuencia Parcial',
        help='Secuencia de confirmación de aceptación parcial de comprobante electrónico. Dejar '
        'en blanco y el sistema automáticamente se lo creará.',
        readonly=False, copy=False,
    )
    RCE_sequence_id = fields.Many2one(
        'ir.sequence',
        string='Secuencia Rechazo',
        help='Secuencia de confirmación de rechazo de comprobante electrónico. Dejar '
        'en blanco y el sistema automáticamente se lo creará.',
        readonly=False, copy=False,
    )
    FEC_sequence_id = fields.Many2one(
        'ir.sequence',
        string='Secuencia de Facturas Electrónicas de Compra',
        readonly=False, copy=False,
    )

    invoice_qr_type = fields.Selection([('by_url', 'Invoice Url'), ('by_info', 'Invoice Text Information')],
                                       default='by_url',
                                       required=True)
    invoice_field_ids = fields.One2many('invoice.qr.fields',
                                        'company_id',
                                        string="Invoice Field's")

    # Se agrega campos para consultar información de exoneraciones
    ultima_respuesta_exo = fields.Text(string="Last API EXONET Response",
                                       help="Last API EXONET Response, this allows debugging errors if they exist")
    url_base_exo = fields.Char(string="URL Base EXONET", help="URL Base ENDPOINT EXONET",
                               default="https://api.hacienda.go.cr/fe/ex?")

    @api.onchange('vat')
    def _onchange_vat_sync_registry(self):
        if self.vat:
            self.company_registry = self.vat

    @api.constrains('invoice_qr_type', 'invoice_field_ids')
    def check_invoice_field_ids(self):
        if self.invoice_qr_type == 'by_info' and not self.invoice_field_ids:
            raise UserError(_("Please Add Invoice Field's"))

    @api.onchange('phone')
    def _onchange_phone(self):
        if self.phone:
            phone = phonenumbers.parse(self.phone, self.country_id.code)
            valid = phonenumbers.is_valid_number(phone)
            if not valid:
                alert = {
                    'title': 'Atención',
                    'message': 'Número de teléfono inválido'
                }
                return {'value': {'phone': ''}, 'warning': alert}

    @api.model
    def create(self, vals):
        """ Try to automatically add the Comprobante Confirmation sequence to the company.
            It will attempt to create and assign before storing. The sequence that is
            created will be coded with the following syntax:
                account.invoice.supplier.<tipo>.<company_name>
            where tipo is: accept, partial or reject, and company_name is either the first word
            of the name or commercial name.
        """
        new_comp_id = super().create(vals)
        # new_comp = self.browse(new_comp_id)
        new_comp_id.try_create_configuration_sequences()
        new_comp_id.sudo().filtered('signature')._cr_set_key_expiration()
        return new_comp_id

    def write(self, vals):
        result = super().write(vals)
        if 'signature' in vals or 'frm_pin' in vals:
            self._cr_set_key_expiration(keep='date_expiration_sign' in vals)
        return result

    def _cr_set_key_expiration(self, keep=False):
        """The due date comes from the key itself, so it is kept as soon as the key or its PIN is saved (it used to be
        read only by the connection test). A key the PIN does not open leaves no date and does not stop the save: the
        two may be saved one at a time, and the connection test and the sending say what is wrong."""
        for company in self.sudo().with_context(bin_size=False):
            expiration = False
            if company.signature and company.frm_pin:
                try:
                    expiration = api_facturae.p12_expiration_date(company.signature, company.frm_pin)
                except UserError:
                    expiration = False
            if expiration or not keep:
                company.date_expiration_sign = expiration

    def get_days_left(self):
        today = datetime.today()
        date_due = self.date_expiration_sign
        if not date_due:
            return -1
        range_days = date_due - today

        return range_days.days

    def get_message_to_send(self):
        # The notice goes to users, whose own company may be another one: the cron says which key it is about
        company = self.browse(self.env.context.get('einvoice_company_id')) or self
        days_left = company.get_days_left()

        message = ''
        if not company.date_expiration_sign:
            message = ('No se pudo leer el vencimiento de su llave criptográfica: revise la llave y el PIN de la '
                       'compañía')
        elif days_left >= 0:
            message = f'Su llave criptográfica está a punto de expirar, le quedan {days_left} día(s)'
        else:
            message = f'No podrá validar porque su llave criptográfica expiró hace {abs(days_left)} día(s)'

        return f'{company.name}: {message}'

    def _cron_send_email_notifications(self):
        today = datetime.now()
        template = self.env.ref('cr_electronic_invoice.email_template_edi_expiration_notice', False)
        if not template:
            return

        template_values = {
            # 19-port: was Mako "${object.email|safe}" - not valid in Odoo 19's
            # Jinja-style inline_template engine, so it rendered literally as the
            # recipient address (every notification silently undelivered). This
            # write() runs on every cron execution, so it was also re-breaking
            # the email_to the data file (mail_template_data.xml) fixes.
            'email_to': '{{ object.email }}',
            'email_cc': False,
            'auto_delete': True,
            'partner_to': False,
            'scheduled_date': False,
        }
        template.write(template_values)

        for company in self.search([]):
            # without a key there is nothing to announce (a new company keeps the 1985 default as its date)
            if not company.range_days or not company.sudo().with_context(bin_size=False).signature:
                continue
            date_due = company.date_expiration_sign
            # no date: the key or its PIN could not be read, and the notice says so
            if date_due and today < date_due - timedelta(days=company.range_days):
                continue
            for user in company.send_user_ids:
                if user.email:
                    # one address the server refuses does not leave the other companies without their notice
                    template.with_context(lang=user.lang, einvoice_company_id=company.id).send_mail(
                        user.id, force_send=True, raise_exception=False)

    def try_create_configuration_sequences(self):
        """ Try to automatically add the Comprobante Confirmation sequence to the company.
            It will first check if sequence already exists before attempt to create. The s
            equence is coded with the following syntax:
                account.invoice.supplier.<tipo>.<company_name>
            where tipo is: accept, partial or reject, and company_name is either the first word
            of the name or commercial name.
        """
        company_subname = self.commercial_name
        if not company_subname:
            company_subname = getattr(self, 'name')
        company_subname = company_subname.split(' ')[0].lower()
        ir_sequence = self.env['ir.sequence']
        to_write = {}
        for field, seq_code, seq_name in _TIPOS_CONFIRMACION:
            if not getattr(self, field, None):
                seq_code += company_subname
                seq = self.env.ref(seq_code, raise_if_not_found=False) or ir_sequence.create({
                    'name': seq_name,
                    'code': seq_code,
                    'implementation': 'standard',
                    'padding': 10,
                    'use_date_range': False,
                    'company_id': getattr(self, 'id'),
                })
                to_write[field] = seq.id

        if to_write:
            self.write(to_write)

    def test_get_token(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only an administrator may test the connection with Hacienda.'))
        if self.frm_ws_ambiente == 'disabled':
            return
        self.get_expiration_date()
        # get_token_hacienda() only ever reads `.company_id` (.id, .frm_ws_identificador,
        # .frm_ws_password) off its first argument, so build a throwaway, non-persisted
        # stand-in record whose company_id is THIS company (self). Passing self.env.user
        # directly is wrong: res.users.company_id is that user's own stored default/main
        # company, which in a multi-company setup is generally NOT self - e.g. an admin
        # editing company B's connection settings while their own default company is A
        # would silently test company A's credentials instead of company B's.
        stand_in = self.env.user.new({'company_id': self.id})
        token_m_h = api_facturae.get_token_hacienda(
            stand_in, self.frm_ws_ambiente)
        if token_m_h:
            environment = dict(self._fields['frm_ws_ambiente']._description_selection(self.env))
            self.message_post(
                subject=_('Info'),
                body=_('Conexión correcta con Hacienda (%(environment)s). La llave criptográfica vence el %(date)s.',
                       environment=environment.get(self.frm_ws_ambiente, self.frm_ws_ambiente),
                       date=format_date(self.env, self.date_expiration_sign)))
        else:
            self.message_post(
                subject=_('Error'),
                body=_("Datos Incorrectos"))

    @staticmethod
    def _cr_stag_add_sequences(plan, record, branch, sequence_fields):
        """Adds the sequences of a journal (or a till) to the plan under its branch and terminal."""
        for field, tipo in sequence_fields:
            if record[field]:
                plan[record[field]].add(branch + (fe_enums.TipoDocumento[tipo],))

    def _cr_stag_sequence_plan(self, highest):
        """{sequence: (branch, terminal, document type code) it numbers}. A journal numbers its documents under
        its own branch and terminal (or the company's); the company-wide FEC and REP sequences number under
        every branch, so they take all the ones Hacienda holds for their type."""
        plan = defaultdict(set)
        # sudo: the caller is an administrator, and the company may not be one of their active companies
        for journal in self.env['account.journal'].sudo().search([('company_id', '=', self.id)]):
            branch = (journal.sucursal or self.sucursal_MR, journal.terminal or self.terminal_MR)
            self._cr_stag_add_sequences(plan, journal, branch, _JOURNAL_SEQUENCES)
        # every sequence next_by_code('sequence.REP') may pick for this company: moving one forward is harmless
        reps = self.env['ir.sequence'].sudo().search(
            [('code', '=', 'sequence.REP'), ('company_id', 'in', (self.id, False))])
        for sequences, tipo in ((self.FEC_sequence_id, 'FEC'), (reps, 'REP')):
            code = fe_enums.TipoDocumento[tipo]
            for sequence in sequences:
                plan[sequence] |= {key for key in highest if key[2] == code}
        return plan

    def _cr_sequence_counter(self, sequence):
        """What hands out the next number: the sequence, or its range for today when it uses date ranges."""
        if not sequence.use_date_range:
            return sequence
        today = fields.Date.context_today(self)
        date_range = sequence.date_range_ids.filtered(lambda r: r.date_from <= today <= r.date_to)[:1]
        return date_range or sequence._create_date_range_seq(today)

    def action_sync_stag_consecutives(self):
        """Test databases share Hacienda's test environment, so a number another database already sent is
        rejected ("La numeración consecutiva ... ya existe"). Moves each electronic document sequence past the
        highest number Hacienda holds for it. Never moves a sequence back."""
        self.ensure_one()
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only an administrator may change the numbering of electronic documents.'))
        if self.frm_ws_ambiente != 'api-stag':
            raise UserError(_('The numbering is only synchronised with Hacienda in the test environment. In '
                              'production the numbering in Odoo is the one that counts.'))
        stand_in = self.env.user.new({'company_id': self.id})
        token = api_facturae.get_token_hacienda(stand_in, self.frm_ws_ambiente)
        highest = api_facturae.get_issued_consecutives(self, token)
        # a sequence without a company may also number the real documents of a company in production
        production_elsewhere = self.sudo().search_count(
            [('id', '!=', self.id), ('frm_ws_ambiente', '=', 'api-prod')])
        changes, skipped = [], []
        for sequence, keys in self._cr_stag_sequence_plan(highest).items():
            sequence = sequence.sudo()
            top = max((highest.get(key, 0) for key in keys), default=0)
            counter = self._cr_sequence_counter(sequence)
            current = counter.number_next_actual
            if top < current:
                continue
            owner = sequence.company_id
            if (owner != self and owner.frm_ws_ambiente == 'api-prod') if owner else production_elsewhere:
                skipped.append(sequence.display_name)
                continue
            counter.write({'number_next': top + 1})
            changes.append((sequence.display_name, current, top + 1))
        if changes:
            rows = Markup('').join(
                Markup('<li>%s: %s &rarr; %s</li>') % (name, before, after) for name, before, after in sorted(changes))
            body = Markup('%s<ul>%s</ul>') % (
                _('Numbering synchronised with Hacienda (test environment). Next numbers:'), rows)
        else:
            body = Markup('<p>%s</p>') % _('Numbering synchronised with Hacienda (test environment): every '
                                           'sequence was already past the numbers Hacienda holds.')
        body += Markup('<p>%s</p>') % _('Acceptance messages (CCE, CPCE, RCE) are not listed by Hacienda and '
                                         'were not checked.')
        if skipped:
            body += Markup('<p>%s</p>') % _(
                'Not moved because they are shared with a company in production: %s', ', '.join(sorted(skipped)))
        self.message_post(subject=_('Info'), body=body)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'message': _('%s sequences moved forward.', len(changes)) if changes
                else _('No sequence needed to move.'),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def get_expiration_date(self):
        if self.signature and self.frm_pin:
            self.date_expiration_sign = api_facturae.p12_expiration_date(self.signature, self.frm_pin)
        else:
            self.message_post(
                subject=_('Error'),
                body=_("Signature requerido"))

    def action_get_economic_activities(self):
        result = self.partner_id.action_get_economic_activities()

        fetched = self.partner_id.with_context(active_test=False).economic_activities_ids
        EconomicActivity = self.env['economic.activity'].with_context(active_test=False)

        # Remove this company from all previously linked activities.
        stale = EconomicActivity.search([('company_ids', 'in', self.ids)])
        stale.write({'company_ids': [(3, self.id)]})

        # Deactivate activities that now belong to no company.
        orphaned = stale.filtered(lambda a: not a.company_ids)
        orphaned.write({'active': False})

        if fetched:
            fetched.write({'company_ids': [(4, self.id)]})
            self.legal_name = self.partner_id.name
            if not self.activity_id:
                self.activity_id = fetched[0]

        return result
