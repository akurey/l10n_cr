import base64
import datetime
import logging
import re
import secrets
from collections import defaultdict
from xml.sax.saxutils import escape
import pytz
from lxml import etree
from odoo import Command, models, fields, api, _
from odoo.exceptions import UserError
from odoo.tools.misc import get_lang
from .qr_generator import GenerateQrCode
from odoo.tools import float_compare, float_round, formatLang, html2plaintext
from markupsafe import Markup
from num2words import num2words

from . import api_facturae
from .identification import LEGAL_ID_CODE, clean_identification, is_legal_id
from .reference_code import MANUAL_REFERENCE_CODE_DOMAIN
from .. import extensions
from .fe_enums import TRANSACTION_TYPES

_logger = logging.getLogger(__name__)

# Discount code (CodigoDescuento) sent when the line has none: "Descuento Comercial".
DEFAULT_DISCOUNT_CODE = '07'
DEFAULT_DISCOUNT_NATURE = 'Descuento Comercial'
# Gifts and bonuses: their VAT is charged on the amount before the discount, which a negative line does not carry
CODES_NOT_FOR_NEGATIVE_LINES = ('01', '02', '03')
# A line takes up to 5 discounts, and one of them may be its own
MAX_SHARED_DISCOUNTS = 4

EXONERATION_FISCAL_POSITION = "Exonerado 13%"
# Authorization types whose exoneration cites the article and clause of the law (Articulo and Inciso in the XML,
# see api_facturae.gen_xml_v4_4)
EXONERATION_LAW_REFERENCE_TYPES = ('02', '03', '08')
# States that need someone to act: the company is alerted when a document enters one of them.
EINVOICE_PROBLEM_STATES = ('error', 'rechazado')
# Hacienda has the document and has not refused it: for them it exists
EINVOICE_IN_PROCESS_STATES = ('recibido', 'procesando')
EINVOICE_LIVE_STATES = ('aceptado', *EINVOICE_IN_PROCESS_STATES)
# Sends that fail because Hacienda is unavailable before the document is left in 'error'.
MAX_SEND_ATTEMPTS = 10
EINVOICE_ISSUE_ACTIVITY = 'cr_electronic_invoice.mail_activity_einvoice_issue'
# Reference document type (reference.document code) of each electronic document type.
REFERENCE_DOCUMENT_CODES = {'FE': '01', 'ND': '02', 'NC': '03', 'TE': '04', 'FEE': '19'}
# TipoDocIR of the replacement of a document Hacienda rejected, whatever its type. Declared as an invoice (01) or a
# ticket (04), Hacienda looks for the key among the accepted documents and rejects the replacement too (-29).
REJECTED_DOCUMENT_REFERENCE = '10'
# TipoDocRefOTRO of the reference an FEC carries by default (Hacienda: 5 to 100 characters).
FEC_REFERENCE_DOCUMENT_OTHER = 'Documento del proveedor'


class InvoiceLineElectronic(models.Model):
    _inherit = "account.move.line"

    # See AccountInvoiceElectronic.frm_ws_ambiente for why this can't just
    # be "company_id.frm_ws_ambiente" in the view.
    frm_ws_ambiente = fields.Selection(related="company_id.frm_ws_ambiente")

    discount_note = fields.Char()
    transaction_type = fields.Selection(
        TRANSACTION_TYPES, string="Transaction type", default='01', required=True,
        help="TipoTransaccion of the line in the electronic document (v4.4). 03 is own use of goods, taxed: "
             "13% IVA on the product's cost.")
    total_tax = fields.Float()
    third_party_id = fields.Many2one("res.partner", string="Third - other charges")
    tariff_head = fields.Char(string="Tariff item for export invoice")
    categ_name = fields.Char(related='product_id.categ_id.name')
    product_code = fields.Char(related='product_id.default_code')
    economic_activity_id = fields.Many2one("economic.activity", string="Economic activity",
                                           store=True,
                                           context={'active_test': False},
                                           default=False)
    non_tax_deductible = fields.Boolean(string='Indicates if this invoice is non-tax deductible',)
    discount_code_id = fields.Many2one('discount.code', string="Discount Codes")
    other_discount_code = fields.Char(string="Other Discount Code")
    discount_code_code = fields.Char(related="discount_code_id.code", string="Discount Code")

    def _cr_cabys_code(self):
        """The CABYS code sent to Hacienda for this line: the product's, else its category's."""
        self.ensure_one()
        return self.product_id.cabys_code or self.product_id.categ_id.cabys_code or ''

    def _cr_is_discount_line(self):
        """A negative price (a promotion, a reward): it is not a line of the electronic document, it goes as a
        discount of the positive lines with the same taxes, so it has no CABYS to check."""
        self.ensure_one()
        return self.quantity > 0 and self.price_unit < 0

    def _cr_einvoice_has_amount(self):
        """Whether the line is worth something. A line at no price (free shipping, pick-up, a courtesy) is left out of
        the electronic document: Hacienda rejects it (-150), and without it the totals are the same."""
        self.ensure_one()
        return bool(self.quantity and round(self.price_unit, 5))

    def _cr_is_downpayment_deduction(self):
        """The line of a final invoice (or of its credit note) that takes back a down payment."""
        self.ensure_one()
        return bool(self.is_downpayment and self.quantity * self.price_unit < 0)

    def _get_computed_taxes(self):
        """With the exoneration fiscal position, the IVA of each line follows the customer's authorization: its
        percentage, and only on its CABYS codes."""
        taxes = super()._get_computed_taxes()
        move = self.move_id
        if move.is_sale_document(include_receipts=True) and move.show_exoneration:
            # also when its product has no taxes: it keeps those of the lines it discounts
            if self.display_type == 'product' and self._cr_is_discount_line():
                return self._cr_discounted_taxes(taxes)
            if not taxes:
                return taxes
            taxes = taxes._cr_exonerated_for(move.partner_id, self._cr_cabys_code(), move.fiscal_position_id)
        return taxes

    def _cr_discounted_taxes(self, taxes):
        """The taxes of a discount line of an exonerated customer when the taxes are computed again: those the lines
        it discounts get (the lines with the same IVA before exoneration). With several possibilities it keeps its
        own: which lines it discounts is not known here."""
        def before_exoneration(these):
            return {(tax.tax_root if tax.has_exoneration else tax).id for tax in these}

        mine = before_exoneration(self.tax_ids or taxes)
        others = self.move_id.invoice_line_ids.filtered(
            lambda ln: ln.display_type == 'product' and not ln._cr_is_discount_line())
        matching = []
        for line in others:
            theirs = line._get_computed_taxes()
            if before_exoneration(theirs) == mine and theirs not in matching:
                matching.append(theirs)
        return matching[0] if len(matching) == 1 else self.tax_ids or taxes

    def _cr_own_use_price(self):
        """The price of an own-use line (03): the cost of the product, in the currency of the invoice."""
        self.ensure_one()
        move = self.move_id
        product = self.product_id.with_company(move.company_id)
        cost = product.uom_id._compute_price(product.standard_price, self.product_uom_id or product.uom_id)
        return move.company_id.currency_id._convert(
            cost, move.currency_id, move.company_id, move.invoice_date or move.date or fields.Date.context_today(self))

    def _cr_reprice_for_type(self, was_own_use):
        """Changing the transaction type of a line computes its price again only when the change goes into or out of
        own use (03): the cost for 03, the usual price when it leaves 03. Between the other types the price stays:
        a price typed by hand is not replaced by the list price (MIG-289)."""
        for line in self.filtered(lambda ln: ln.product_id and not ln.is_imported
                                  and ln.move_id.is_sale_document(include_receipts=True)
                                  and ln.display_type not in ('line_section', 'line_subsection', 'line_note')):
            if (line.transaction_type == '03') != was_own_use(line):
                line._compute_price_unit()

    def write(self, vals):
        if 'transaction_type' not in vals or 'price_unit' in vals:
            return super().write(vals)
        before = {line.id: line.transaction_type == '03' for line in self}
        result = super().write(vals)
        self._cr_reprice_for_type(lambda line: before.get(line.id, False))
        return result

    @api.onchange('transaction_type')
    def _onchange_transaction_type_reprice(self):
        # A line not saved yet has no previous type: it was own use if its price is the cost of the product.
        self._cr_reprice_for_type(lambda line: bool(
            line._origin.id and line._origin.transaction_type == '03'
            or not line._origin.id and line.product_id and line.price_unit == line._cr_own_use_price()))

    @api.depends('product_id', 'product_uom_id')
    def _compute_price_unit(self):
        super()._compute_price_unit()
        # Own use of goods, taxed (03): the base of the IVA is the cost, never the list price. The cost is the one of
        # the invoice's company, in the currency of the invoice.
        for line in self.filtered(lambda ln: ln.transaction_type == '03' and ln.product_id and not ln.is_imported
                                  and ln.move_id.is_sale_document(include_receipts=True)
                                  and ln.display_type not in ('line_section', 'line_subsection', 'line_note')):
            line.price_unit = line._cr_own_use_price()
        for line in self.filtered(lambda l: l.product_id and l.move_id.is_sale_document(include_receipts=True)
                                  and l.move_id.show_exoneration and not l.is_imported
                                  and l.transaction_type != '03'
                                  and l.display_type not in ('line_section', 'line_subsection', 'line_note')):
            move = line.move_id
            product_taxes = line.product_id.taxes_id._filter_taxes_by_company(move.company_id)
            mapped = move.fiscal_position_id.map_tax(product_taxes)
            exonerated = line._get_computed_taxes()
            if product_taxes and exonerated != mapped:
                price = line.product_id._get_tax_included_unit_price(
                    move.company_id, move.currency_id, move.date, 'sale', product_uom=line.product_uom_id)
                line.price_unit = line.product_id._get_tax_included_unit_price_from_price(
                    price, product_taxes, product_taxes_after_fp=exonerated)

    @api.onchange('product_id')
    def product_changed(self):
        # Check if the product is non deductible to use a non_deductible tax
        if self.product_id.non_tax_deductible:
            taxes = []
            self.non_tax_deductible = True
            for tax in self.tax_ids:
                new_tax = self.env['account.tax'].search([('tax_code', '=', tax.tax_code),
                                                          ('amount', '=', tax.amount),
                                                          ('type_tax_use', '=', 'purchase'),
                                                          ('non_tax_deductible', '=', True),
                                                          ('active', '=', True)], limit=1)
                if new_tax:
                    taxes.append((3, tax.id))
                    taxes.append((4, new_tax.id))
                else:
                    raise UserError(_('There is no "Non tax deductible" tax with the tax percentage of this product'))
            self.tax_ids = taxes
        else:
            self.non_tax_deductible = False

        # Check for the economic activity in the product or
        # product category or company respectively (already set in the invoice when partner selected)
        if self.product_id and self.product_id.economic_activity_id:
            self.economic_activity_id = self.product_id.economic_activity_id
        elif self.product_id and self.product_id.categ_id and self.product_id.categ_id.economic_activity_id:
            self.economic_activity_id = self.product_id.categ_id.economic_activity_id
        else:
            self.economic_activity_id = self.move_id.economic_activity_id


class AccountInvoiceElectronic(models.Model):
    _inherit = "account.move"

    # Odoo's client flattens a many2one to its bare id in the invisible/
    # required expression eval context, so "company_id.frm_ws_ambiente"
    # cannot be read there -- it silently resolves to undefined, meaning
    # any invisible/required condition built on it never fires (fails
    # open: elements meant to hide when disabled stay visible). This related
    # field surfaces the value directly on the record so view expressions
    # can reference "frm_ws_ambiente" as a plain field name instead.
    frm_ws_ambiente = fields.Selection(related="company_id.frm_ws_ambiente")

    number_electronic = fields.Char(string="Electronic number", copy=False, index=True)
    date_issuance = fields.Char(string="Date of issue", copy=False)
    cr_offline_sale_datetime = fields.Datetime(
        string="Sold without internet on", copy=False, readonly=True,
        help="When the sale was made without a connection to issue the document. Its electronic number is given "
             "the situation \"without internet\" and its date of issue is the one of the sale.")
    consecutive_number_receiver = fields.Char(string="Consecutive Receiver Number",
                                              copy=False, readonly=True, index=True)
    state_send_invoice = fields.Selection([('aceptado', 'Aceptado'),
                                           ('rechazado', 'Rechazado'),
                                           ('error', 'Error'),
                                           ('na', 'No Aplica'),
                                           ('ne', 'No Encontrado'),
                                           ('firma_invalida', 'Firma Inválida'),
                                           ('procesando', 'Procesando')], 'Estado FE Proveedor')

    state_tributacion = fields.Selection([('aceptado', 'Aceptado'),
                                          ('rechazado', 'Rechazado'),
                                          ('recibido', 'Recibido'),
                                          ('firma_invalida', 'Firma Inválida'),
                                          ('error', 'Error'),
                                          ('procesando', 'Procesando'),
                                          ('na', 'No Aplica'),
                                          ('ne', 'No Encontrado')], 'Estado FE', copy=False)

    state_invoice_partner = fields.Selection([('1', 'Aceptado'),
                                              ('2', 'Aceptacion parcial'),
                                              ('3', 'Rechazado')], 'Respuesta del Cliente')

    reference_code_id = fields.Many2one("reference.code", string="Reference code",
                                        domain=MANUAL_REFERENCE_CODE_DOMAIN)

    reference_document_id = fields.Many2one("reference.document", string="Reference Document Type")

    # Code 99 "Otros" (notas 9 and 10) requires describing the code actually used:
    # CodigoReferenciaOTRO / TipoDocRefOTRO in the XML, 5 to 100 characters.
    reference_code_other = fields.Char(string="Other reference code", copy=False)
    reference_document_other = fields.Char(string="Other reference document type", copy=False)
    reference_code_code = fields.Char(related="reference_code_id.code")
    reference_document_code = fields.Char(related="reference_document_id.code")
    issues_reference_info = fields.Boolean(compute="_compute_issues_reference_info")

    payment_methods_id = fields.Many2one("payment.methods", string="Payment methods",)

    invoice_id = fields.Many2one("account.move", string="Reference document", copy=False)

    # Also receives every email sent for a customer invoice/credit note: the
    # e-invoice sent once Hacienda accepts it and the one sent from the "Send"
    # wizard. See _message_add_default_recipients below.
    additional_contact_id = fields.Many2one(
        "res.partner", string="Additional Contact", tracking=True,
        help="Contact that receives the invoice emails in addition to the customer.")

    xml_respuesta_tributacion = fields.Binary(string="XML Tributación Response", copy=False, attachment=True)

    electronic_invoice_return_message = fields.Char(string='Hacienda answer', readonly=True)

    fname_xml_respuesta_tributacion = fields.Char(string="XML File Name Tributación Response",
                                                  copy=False)
    xml_comprobante = fields.Binary(string="XML voucher", copy=False, attachment=True)
    fname_xml_comprobante = fields.Char(string="File name XML voucher", copy=False)
    xml_supplier_approval = fields.Binary(string="Vendor XML", copy=False, attachment=True)
    fname_xml_supplier_approval = fields.Char(string="Vendor XML voucher file name", copy=False)
    amount_tax_electronic_invoice = fields.Monetary(string='Total FE taxes', readonly=True)
    amount_total_iva_devuelto = fields.Monetary(string='IVA Devuelto', copy=False, readonly=True)
    amount_total_electronic_invoice = fields.Monetary(string='Total FE', readonly=True)
    tipo_documento = fields.Selection(
        selection=[('FE', 'Factura Electrónica'),
                   ('FEE', 'Factura Electrónica de Exportación'),
                   ('TE', 'Tiquete Electrónico'),
                   ('NC', 'Nota de Crédito'),
                   ('ND', 'Nota de Débito'),
                   ('CCE', 'MR Aceptación'),
                   ('CPCE', 'MR Aceptación Parcial'),
                   ('RCE', 'MR Rechazo'),
                   ('FEC', 'Factura Electrónica de Compra'),
                   ('CONT', 'Factura de Contingencia'),
                   ('disabled', 'Electronic Documents Disabled')],
        string="Voucher Type",
        default='FE',
        help='Indicates the type of document according to the classification of the Ministerio de Hacienda')

    sequence = fields.Char(string='Consecutive', readonly=True, copy=False)

    state_email = fields.Selection([('no_email', 'Sin cuenta de correo'),
                                    ('sent', 'Enviado'),
                                    ('fe_error', 'Error FE')], 'Estado email', copy=False)

    invoice_amount_text = fields.Char(string='Amount in Letters', readonly=True, copy=False)

    ignore_total_difference = fields.Boolean(string="Ignore Difference in Totals", default=False)

    error_count = fields.Integer(string="Number of errors", default="0", copy=False)
    einvoice_checked_at = fields.Datetime(copy=False, readonly=True)  # last status query
    einvoice_resend = fields.Boolean(copy=False, readonly=True)  # "processing" Hacienda may not have
    einvoice_check_count = fields.Integer(copy=False, readonly=True)  # queries without a final answer, not errors
    einvoice_error_detail = fields.Text(
        string="Error Detail", readonly=True, copy=False,
        help="Why the electronic document is not accepted yet: what failed, and whether it is retried "
             "automatically or someone has to fix it.")

    # Activity of whoever issues the voucher: the company on sales, the vendor on purchases (FEC).
    # akcr's IVA report reads it to classify lines as goods or services.
    economic_activity_id = fields.Many2one(
        "economic.activity", string="Issuer Economic Activity", context={'active_test': False},
        compute='_compute_economic_activity_id', store=True, readonly=False, copy=True)

    economic_activities_ids = fields.Many2many('economic.activity', string='Economic activities',
                                               compute='_compute_economic_activities', context={'active_test': False})

    # Activity of whoever receives the voucher (CodigoActividadReceptor): the customer on sales,
    # the company on FEC. Empty on every other document.
    receiver_economic_activity_id = fields.Many2one(
        "economic.activity", string="Receiver Economic Activity",
        compute='_compute_receiver_economic_activity_id', store=True, readonly=False,
        context={'active_test': False})
    receiver_economic_activities_ids = fields.Many2many(
        'economic.activity', string='Receiver economic activities',
        compute='_compute_receiver_economic_activities_ids', context={'active_test': False})

    # Show exoneration form when fiscal_position_id = Exonerado 13%
    show_exoneration = fields.Boolean(
        string="Show Exoneration",
        compute="_compute_show_exoneration",
    )
    # Related fields from partner: displayed and editable on invoice, data lives in res.partner
    exoneration_number = fields.Char(related="partner_id.exoneration_number", string="Exoneration Number", readonly=False)
    type_exoneration = fields.Many2one("aut.ex", related="partner_id.type_exoneration", string="Authorization Type", readonly=False)
    exoneration_issuer = fields.Many2one("issuer.ex", related="partner_id.exoneration_issuer", string="Exoneration Issuer", readonly=False)
    percentage_exoneration = fields.Float(related="partner_id.percentage_exoneration", string="Percentage of VAT Exoneration", readonly=False)
    date_issue = fields.Date(related="partner_id.date_issue", string="Issue Date", readonly=False)
    date_expiration = fields.Date(related="partner_id.date_expiration", string="Expiration Date", readonly=False)
    exoneration_free_trade_zone = fields.Boolean(related="partner_id.exoneration_free_trade_zone")
    exoneration_article = fields.Char(related="partner_id.exoneration_article", string="Exoneration Article", readonly=False)
    exoneration_clause = fields.Char(related="partner_id.exoneration_clause", string="Exoneration Clause", readonly=False)

    not_loaded_invoice = fields.Char(string='Original Invoice Number not loaded', readonly=True)

    not_loaded_invoice_date = fields.Date(string='Original Invoice Date not loaded', readonly=True)

    _number_electronic_uniq = models.Constraint(
        'unique (company_id, number_electronic)',
        "La clave de comprobante debe ser única",
    )

    qr_image = fields.Binary("QR Code", compute='_compute_qr_code')
    qr_image_attachment = fields.Char("QR String")
    partner_vat = fields.Char(string='Partner Tax ID', related="partner_id.vat",
                              store=True, index=True, help="The Parnter Tax Identification Number.")
    company_vat = fields.Char(string='Company Tax ID', related="partner_id.vat",
                              store=True, index=True, help="Your Company Tax Identification Number.")
    # The payment receipt is signed with the company's key from this text: only the code writes it.
    rep_string = fields.Text(copy=False, groups='base.group_system')
    # Opens the XML download of this invoice (link of the portal and of the customer): random, one per invoice.
    xml_download_hash = fields.Char(copy=False, index=True, groups='base.group_system')

    def _compute_qr_code(self):
        for record in self:
            qr_info = ''
            if record.company_id.invoice_qr_type != 'by_info':
                qr_info = self.env['ir.config_parameter'].sudo().get_param('web.base.url')
                qr_info += record.get_portal_url()
            else:
                if record.company_id.invoice_field_ids:
                    dict_result = {}
                    for ffild in record.company_id.invoice_field_ids.mapped('field_id'):
                        if ffild.ttype == 'many2one':
                            dict_result[ffild.field_description] = self[ffild.name].display_name
                        else:
                            dict_result[ffild.field_description] = self[ffild.name]
                    for key, value in dict_result.items():
                        if str(key).__contains__('Partner') or str(key).__contains__(_('Partner')):
                            if record.move_type in ['out_invoice', 'out_refund']:
                                key = str(key).replace(_('Partner'), _('Customer'))
                            elif record.move_type in ['in_invoice', 'in_refund']:
                                key = str(key).replace(_('Partner'), _('Vendor'))
                        qr_info += f"{key} : {value} <br/>"
                    qr_info = html2plaintext(qr_info)
            record.qr_image = GenerateQrCode.generate_qr_code(qr_info)

    def _cr_exoneration_problems(self):
        """Lines whose taxes do not match the customer's authorization: an exoneration on a CABYS it does not cover or
        with another percentage (the customer's data changed), or the full IVA on a CABYS it covers (lines copied from
        a sale order, or set before the authorization was filled in). Hacienda would get a wrong document."""
        self.ensure_one()
        # a discount has no CABYS to check: what it needs is lines with its taxes, said before posting
        # a down payment is not a discount: posting is not stopped for it (the sending says what it cannot send)
        discount_error = self._cr_einvoice_negative_lines(skip_downpayments=True)[2]
        problems = [discount_error] if discount_error else []
        if self.reversed_entry_id:
            return problems + self._cr_reversal_exoneration_problems()
        partner = self.partner_id
        if not 0 < partner.percentage_exoneration <= 100:
            return [_('The customer\'s percentage of VAT exoneration must be between 0 and 100.')]
        if partner.exoneration_free_trade_zone and partner.percentage_exoneration != 100:
            return [_('A Free Trade Zone exoneration (authorization type 08) is always 100 %: set the customer\'s '
                      'percentage of VAT exoneration to 100.')]
        authorized = partner._cr_exoneration_cabys()
        update = _('choose the fiscal position again and press «Update Taxes and Accounts».')
        for line in self.invoice_line_ids.filtered(
                lambda ln: ln.display_type == 'product' and ln._cr_einvoice_has_amount()
                and not ln._cr_is_discount_line() and not ln._cr_is_downpayment_deduction()):
            cabys = line._cr_cabys_code()
            if cabys in authorized and line.tax_ids.filtered(
                    lambda t: t.tax_code == '01' and t.amount and not t.has_exoneration):
                problems.append(_('«%(line)s»: its CABYS code is in the customer\'s authorization but it carries the '
                                  'full IVA: %(update)s', line=line.name, update=update))
            for tax in line.tax_ids.filtered('has_exoneration'):
                if not tax.tax_root:
                    problems.append(_('«%(line)s»: the exonerated tax «%(tax)s» has no Parent Tax.',
                                      line=line.name, tax=tax.name))
                    continue
                expected = float_round(tax.tax_root.amount * partner.percentage_exoneration / 100, 2)
                if cabys not in authorized:
                    problems.append(_('«%(line)s»: its CABYS code (%(cabys)s) is not in the customer\'s authorization.',
                                      line=line.name, cabys=line._cr_cabys_code() or '-'))
                elif float_compare(tax.percentage_exoneration, expected, precision_digits=2):
                    problems.append(_('«%(line)s»: its exoneration is not the customer\'s %(percentage)s%%: '
                                      '%(update)s', line=line.name, update=update,
                                      percentage=f'{partner.percentage_exoneration:g}'))
        return problems

    def _cr_exoneration_missing_fields(self):
        """The customer's authorization fields this exonerated document still lacks (their labels). A Free Trade Zone
        exoneration is granted by law and has no expiration date; it still lists the CABYS codes of the company's
        activity, the only ones it covers. Types 02, 03 and 08 also cite the article and clause of the law."""
        self.ensure_one()
        partner = self.partner_id
        cites_the_law = partner.type_exoneration.code in EXONERATION_LAW_REFERENCE_TYPES
        required = [
            (partner.exoneration_number, _("Exoneration Number")),
            (partner.type_exoneration, _("Authorization Type")),
            (partner.exoneration_issuer, _("Exoneration Issuer")),
            (partner.percentage_exoneration, _("Percentage of VAT Exoneration")),
            (partner.date_issue, _("Issue Date")),
            (partner.date_expiration or partner.exoneration_free_trade_zone, _("Expiration Date")),
            (partner._cr_exoneration_cabys() or self.reversed_entry_id, _("Authorized CABYS Codes")),
            (partner.exoneration_article or not cites_the_law, _("Exoneration Article")),
            (partner.exoneration_clause or not cites_the_law, _("Exoneration Clause")),
        ]
        return [label for value, label in required if not value]

    def _cr_reversal_exoneration_problems(self):
        """A credit note keeps the exoneration of the invoice it reverses (the authorization may have changed since):
        a CABYS the invoice exonerated carries the same IVA taxes as one of its lines (not the full IVA instead or on
        top of the exoneration, nor no IVA), and a CABYS the invoice did not exonerate is not exonerated either."""
        self.ensure_one()
        invoice = self.reversed_entry_id

        def iva_of(line):
            return line.tax_ids.filtered(lambda t: t.has_exoneration or t.tax_code == '01')

        given = {}  # CABYS -> the IVA taxes of each of the invoice's lines with it
        for line in invoice.invoice_line_ids.filtered(
                lambda ln: ln.display_type == 'product' and not ln._cr_is_discount_line()
                and not ln._cr_is_downpayment_deduction()):
            given.setdefault(line._cr_cabys_code(), []).append(iva_of(line))
        problems = []
        for line in self.invoice_line_ids.filtered(
                lambda ln: ln.display_type == 'product' and not ln._cr_is_discount_line()
                and not ln._cr_is_downpayment_deduction()):
            options = given.get(line._cr_cabys_code(), [])
            expected = self.env['account.tax'].union(*options).filtered('has_exoneration')
            iva = iva_of(line)
            exonerated = iva.filtered('has_exoneration')
            if expected and iva not in options:
                problems.append(_('«%(line)s»: the invoice it reverses, %(invoice)s, exonerated it with %(tax)s: the '
                                  'credit note must use the same tax.', line=line.name, invoice=invoice.name,
                                  tax=', '.join(expected.mapped('name'))))
            elif exonerated and not expected:
                problems.append(_('«%(line)s»: its exoneration (%(tax)s) is not the one of the invoice it reverses, '
                                  '%(invoice)s.', line=line.name, tax=', '.join(exonerated.mapped('name')),
                                  invoice=invoice.name))
        return problems

    @api.depends("fiscal_position_id", "fiscal_position_id.name", "move_type")
    def _compute_show_exoneration(self):
        for inv in self:
            inv.show_exoneration = (
                inv.move_type in ("out_invoice", "out_refund")
                and bool(inv.fiscal_position_id)
                and inv.fiscal_position_id.name == EXONERATION_FISCAL_POSITION
            )

    @api.depends('partner_id', 'company_id', 'move_type')
    @api.onchange('partner_id', 'company_id')
    def _compute_economic_activities(self):
        # only the choices: reading them must not write on the document, which many users can only read
        for inv in self:
            if inv.move_type in ('in_invoice', 'in_refund'):
                inv.economic_activities_ids = inv.partner_id.economic_activities_ids
            else:
                inv.economic_activities_ids = self.env['economic.activity'].search([('active', '=', False)])

    @api.depends('partner_id', 'company_id', 'move_type')
    def _compute_economic_activity_id(self):
        for inv in self:
            if inv.move_type in ('in_invoice', 'in_refund'):
                inv.economic_activity_id = inv.partner_id.activity_id
            else:
                inv.economic_activity_id = inv.company_id.activity_id

    @api.depends('partner_id', 'company_id', 'move_type', 'tipo_documento')
    def _compute_receiver_economic_activity_id(self):
        for inv in self:
            if inv.move_type in ('out_invoice', 'out_refund'):
                default_activity = inv.partner_id.activity_id
            elif inv.tipo_documento == 'FEC':
                default_activity = inv.company_id.activity_id
            else:
                inv.receiver_economic_activity_id = False
                continue
            # action_post rewrites tipo_documento: keep the user's choice while it is still valid
            if inv.receiver_economic_activity_id not in inv.receiver_economic_activities_ids:
                inv.receiver_economic_activity_id = default_activity

    @api.depends('partner_id', 'company_id', 'move_type', 'tipo_documento')
    def _compute_receiver_economic_activities_ids(self):
        for inv in self:
            if inv.move_type in ('out_invoice', 'out_refund'):
                inv.receiver_economic_activities_ids = (
                    inv.partner_id.economic_activities_ids | inv.partner_id.activity_id)
            elif inv.tipo_documento == 'FEC':
                inv.receiver_economic_activities_ids = (
                    inv.company_id.economic_activity_ids | inv.company_id.activity_id)
            else:
                inv.receiver_economic_activities_ids = False

    @api.onchange('partner_id')
    def _onchange_partner_id(self):
        super()._onchange_partner_id()
        self.payment_methods_id = self.partner_id.payment_methods_id

        if self.move_type in ('in_invoice', 'in_refund'):
            if self.partner_id:
                self.economic_activities_ids = self.partner_id.economic_activities_ids
                self.economic_activity_id = self.partner_id.activity_id
            else:
                self.economic_activity_id = False
                self.economic_activities_ids = []
        else:
            self.economic_activities_ids = self.env['economic.activity'].search([('active', '=', True)])
            self.economic_activity_id = self.company_id.activity_id

        if self.partner_id and self.partner_id.export:
            self.tipo_documento = 'FEE'
        elif self.move_type == 'out_refund':
            self.tipo_documento = 'NC'
        elif self.partner_id and self.partner_id.vat:
            if self.partner_id.country_id and self.partner_id.country_id.code != 'CR':
                self.tipo_documento = 'TE'
            elif self.partner_id.identification_id and self.partner_id.identification_id.code == '05':
                self.tipo_documento = 'TE'
            else:
                self.tipo_documento = 'FE'
        else:
            self.tipo_documento = 'TE'

    def _message_add_default_recipients(self):
        # Every invoice mail template has use_default_to=True, so its recipients come
        # from here - both for template.send_mail() (Hacienda acceptance) and for
        # account.move.send's _get_default_mail_partner_ids (the "Send" wizard).
        # Not _mail_get_partners: portal notifications read .id on its result and
        # would fail with "Expected singleton" once it holds two partners.
        results = super()._message_add_default_recipients()
        for move in self:
            if move.is_sale_document() and move.additional_contact_id:
                results[move.id]['partners'] |= move.additional_contact_id
        return results

    def action_invoice_sent_mass(self):

        if self.invoice_id.move_type in ['in_invoice', 'in_refund']:
            email_template = self.env.ref('cr_electronic_invoice.email_template_invoice_vendor',
                                          raise_if_not_found=False)
        else:
            email_template = self.env.ref('account.email_template_edi_invoice', raise_if_not_found=False)

        email_template.attachment_ids = [(5, 0, 0)]

        lang = False
        if email_template:
            lang = email_template._render_lang(self.ids)[self.id]
        if not lang:
            lang = get_lang(self.env).code

        if self.company_id.frm_ws_ambiente == 'disabled':
            pass
        elif self.partner_id and self.partner_id.email:

            domain = [('res_model', '=', 'account.move'),
                      ('res_id', '=', self.id),
                      ('res_field', '=', 'xml_comprobante'),
                      ('name', '=', self.tipo_documento + '_' + self.number_electronic + '.xml')]
            attachment = self.env['ir.attachment'].sudo().search(domain, limit=1)

            if attachment:
                domain_resp = [('res_model', '=', 'account.move'),
                               ('res_id', '=', self.id),
                               ('res_field', '=', 'xml_respuesta_tributacion'),
                               ('name', '=', 'AHC_' + self.number_electronic + '.xml')]
                attachment_resp = self.env['ir.attachment'].sudo().search(domain_resp, limit=1)

                if attachment_resp:
                    # attachment_resp.name = self.fname_xml_respuesta_tributacion
                    fname_xml_comprobante = self.fname_xml_comprobante
                    attach_copy = self.env['ir.attachment'].create({'name': fname_xml_comprobante,
                                                                    'type': 'binary',
                                                                    'datas': self.xml_comprobante,
                                                                    'res_name': fname_xml_comprobante,
                                                                    'mimetype': 'text/xml'})
                    fname_xml_respuesta_tributacion = self.fname_xml_respuesta_tributacion
                    attach_resp_copy = self.env['ir.attachment'].create({'name': fname_xml_respuesta_tributacion,
                                                                         'type': 'binary',
                                                                         'datas': self.xml_respuesta_tributacion,
                                                                         'res_name': fname_xml_respuesta_tributacion,
                                                                         'mimetype': 'text/xml'})
                    email_template.attachment_ids = [(6, 0, [attach_copy.id, attach_resp_copy.id])]
                    email_template.with_context(type='binary',
                                                default_type='binary').send_mail(self.id,
                                                                                 raise_exception=False,
                                                                                 force_send=True)

                    email_template.attachment_ids = [(5, 0, 0)]
                else:
                    raise UserError(_('Response XML from Hacienda has not been received'))
            else:
                raise UserError(_('Invoice XML has not been generated for id:' + str(self.id)))

        else:
            raise UserError(_('Partner is not assigne to this invoice'))

    def action_invoice_sent(self):
        self.ensure_one()

        email_template = self.move_type in ['in_invoice', 'in_refund'] and \
            self.env.ref('cr_electronic_invoice.email_template_invoice_vendor', raise_if_not_found=False) or \
            self.env.ref('account.email_template_edi_invoice',
                         raise_if_not_found=False)

        email_template.attachment_ids = [(5, 0, 0)]

        lang = False
        if email_template:
            lang = email_template._render_lang(self.ids)[self.id]
        if not lang:
            lang = get_lang(self.env).code

        if self.company_id.frm_ws_ambiente == 'disabled':
            pass
        elif self.partner_id and self.partner_id.email:  # and not i.partner_id.opt_out:

            domain = [('res_model', '=', self._name),
                      ('res_id', '=', self.id),
                      ('res_field', '=', 'xml_comprobante'),
                      ('name', '=', self.tipo_documento + '_' + self.number_electronic + '.xml')]
            attachment = self.env['ir.attachment'].sudo().search(
                domain, limit=1)
            if attachment:
                domain_resp = [('res_model', '=', self._name),
                               ('res_id', '=', self.id),
                               ('res_field', '=', 'xml_respuesta_tributacion'),
                               ('name', '=', 'AHC_' + self.number_electronic + '.xml')]
                attachment_resp = self.env['ir.attachment'].sudo().search(
                    domain_resp, limit=1)

                if attachment_resp:
                    # attachment_resp.name = self.fname_xml_respuesta_tributacion
                    fname_xml_comprobante = self.fname_xml_comprobante
                    fname_xml_respuesta_tributacion = self.fname_xml_respuesta_tributacion
                    attach_copy = self.env['ir.attachment'].create({'name': fname_xml_comprobante,
                                                                    'type': 'binary',
                                                                    'datas': self.xml_comprobante,
                                                                    'res_name': fname_xml_comprobante,
                                                                    'mimetype': 'text/xml'})
                    attach_resp_copy = self.env['ir.attachment'].create({'name': fname_xml_respuesta_tributacion,
                                                                         'type': 'binary',
                                                                         'datas': self.xml_respuesta_tributacion,
                                                                         'res_name': fname_xml_respuesta_tributacion,
                                                                         'mimetype': 'text/xml'})
                    email_template.attachment_ids = [
                        (6, 0, [attach_copy.id, attach_resp_copy.id])
                    ]
                else:
                    raise UserError(
                        _('Response XML from Hacienda has not been received'))
        else:
            raise UserError(_('Partner is not assigne to this invoice'))

        compose_form = self.env.ref(
            'account.account_move_send_wizard_form', raise_if_not_found=False)
        ctx = dict(
            active_model='account.move',
            active_ids=[self.id],
            default_template_id=email_template and email_template.id or False,
        )

        return {
            'name': _('Send Invoice'),
            'type': 'ir.actions.act_window',
            'view_type': 'form',
            'view_mode': 'form',
            'res_model': 'account.move.send.wizard',
            'views': [(compose_form.id if compose_form else False, 'form')],
            'view_id': compose_form.id if compose_form else False,
            'target': 'new',
            'context': ctx,
        }

    @api.onchange('xml_supplier_approval')
    def onchange_xml_supplier_approval(self):
        if self.xml_supplier_approval and not self.partner_id:
            self.create_partner_from_xml()

    def load_xml_data(self):
        account = False
        analytic_account = False
        product = False

        purchase_journal = self.env['account.journal'].search(
            [('type', '=', 'purchase')], limit=1)
        default_account_id = purchase_journal.expense_account_id.id
        if default_account_id:
            account = self.env['account.account'].search(
                [('id', '=', default_account_id)], limit=1)
            load_lines = purchase_journal.load_lines
        else:
            default_account_id = self.env['ir.config_parameter'].sudo(
            ).get_param('expense_account_id')
            load_lines = bool(
                self.env['ir.config_parameter'].sudo().get_param('load_lines'))
            if default_account_id:
                account = self.env['account.account'].search(
                    [('id', '=', default_account_id)], limit=1)

        analytic_account_id = purchase_journal.expense_analytic_account_id.id
        if analytic_account_id:
            analytic_account = self.env['account.analytic.account'].search(
                [('id', '=', analytic_account_id)], limit=1)
        else:
            analytic_account_id = self.env['ir.config_parameter'].sudo(
            ).get_param('expense_analytic_account_id')
            if analytic_account_id:
                analytic_account = self.env['account.analytic.account'].search([('id', '=', analytic_account_id)],
                                                                               limit=1)

        product_id = purchase_journal.expense_product_id.id

        if product_id:
            product = self.env['product.product'].search(
                [('id', '=', product_id)], limit=1)
        else:
            product_id = self.env['ir.config_parameter'].sudo(
            ).get_param('expense_product_id')
            if product_id:
                product = self.env['product.product'].search(
                    [('id', '=', product_id)], limit=1)

        api_facturae.load_xml_data(
            self, load_lines, account, product, analytic_account)

    def action_send_mrs_to_hacienda(self):
        api_facturae.check_einvoice_sender(self.env)
        if self.state_invoice_partner:
            self.state_tributacion = False
            self.send_mrs_to_hacienda()
        else:
            raise UserError(_('You must select the aceptance state: Accepted, Parcial Accepted or Rejected'))

    def send_mrs_to_hacienda(self):
        api_facturae.check_einvoice_sender(self.env)
        for inv in self:
            if inv.company_id.frm_ws_ambiente == 'disabled':
                continue
            if inv.xml_supplier_approval:

                # Verificar si el MR ya fue enviado y estamos esperando la confirmación
                if inv.state_tributacion == 'procesando':

                    token_m_h = api_facturae.get_token_hacienda(
                        inv, inv.company_id.frm_ws_ambiente)

                    api_facturae.consulta_documentos(inv, inv,
                                                     inv.company_id.frm_ws_ambiente,
                                                     token_m_h,
                                                     api_facturae.get_time_hacienda(),
                                                     False)
                else:

                    if inv.state_tributacion and inv.state_tributacion in ('aceptado', 'rechazado', 'na'):
                        raise UserError(_('Warning!.\n The supplier invoice has already been confirmed'))

                    if abs(inv.amount_total_electronic_invoice - inv.amount_total) > 1:
                        inv.state_tributacion = 'error'
                        inv.message_post(subject=_('Error'),
                                         body=_('Warning!.\n Total amount does not match XML amount'))
                        continue

                    elif not inv.xml_supplier_approval:
                        inv.state_tributacion = 'error'
                        inv.message_post(subject=_('Error'),
                                         body=_('Warning!.\n XML file not loaded'))
                        continue

                    elif not inv.company_id.sucursal_MR or not inv.company_id.terminal_MR:
                        inv.state_tributacion = 'error'
                        inv.message_post(subject=_('Error'),
                                         body=_('Warning!.\n Please configure the purchase journal, ' +
                                                'terminal and branch'))
                        continue

                    if not inv.state_invoice_partner:
                        inv.state_tributacion = 'error'
                        msg_body = _("Warning!\nYou must first select the response type for the uploaded file.")
                        inv.message_post(subject=_('Error'),
                                         body=msg_body)
                        continue

                    if inv.company_id.frm_ws_ambiente != 'disabled' and inv.state_invoice_partner:

                        # 19-port: chatter bodies must be Markup - since Odoo 17 message_post escapes a
                        # plain str, so these tags were shown as text. The literals are Markup; the values
                        # added below (plain str) are escaped by Markup's + operator.
                        message_description = Markup(_("<p><b>Enviando Mensaje Receptor</b></p>"))

                        # '''Si por el contrario es un documento nuevo, asignamos todos los valores'''
                        if not inv.xml_comprobante or inv.state_invoice_partner not in ['procesando', 'aceptado']:

                            if inv.state_invoice_partner == '1':
                                detalle_mensaje = 'Aceptado'
                                tipo = 1
                                tipo_documento = 'CCE'
                                sequence = inv.company_id.CCE_sequence_id.next_by_id()

                            elif inv.state_invoice_partner == '2':
                                detalle_mensaje = 'Aceptado parcial'
                                tipo = 2
                                tipo_documento = 'CPCE'
                                sequence = inv.company_id.CPCE_sequence_id.next_by_id()
                            else:
                                detalle_mensaje = 'Rechazado'
                                tipo = 3
                                tipo_documento = 'RCE'
                                sequence = inv.company_id.RCE_sequence_id.next_by_id()

                            # '''Si el mensaje fue rechazado, necesitamos generar un nuevo id'''
                            if inv.state_tributacion in ['rechazado', 'error']:
                                message_description += Markup('<p><b>')
                                message_description += Markup(_('Consecutive Switching of Receiver Message</b><br/>'))
                                message_description += Markup('</b><br/>')
                                message_description += Markup(_('<b>Previous consecutive:</b>'))
                                message_description += inv.consecutive_number_receiver
                                message_description += Markup('<br/>')
                                message_description += Markup(_('<b>Previous state: </b>'))
                                message_description += inv.state_tributacion
                                message_description += Markup('</p>')

                            # '''Solicitamos la clave para el Mensaje Receptor'''
                            response_json = api_facturae.get_clave_hacienda(inv,
                                                                            tipo_documento,
                                                                            sequence,
                                                                            inv.company_id.sucursal_MR,
                                                                            inv.company_id.terminal_MR)

                            inv.consecutive_number_receiver = response_json.get(
                                'consecutivo')
                            # '''Generamos el Mensaje Receptor'''
                            if inv.amount_total_electronic_invoice is None or inv.amount_total_electronic_invoice == 0:
                                inv.state_tributacion = 'error'
                                msg_body = _('The Total amount of the Invoice for the Message Receiver is invalid')
                                inv.message_post(subject=_('Error'),
                                                 body=msg_body)
                                continue

                            xml = api_facturae.gen_xml_mr_4_4(
                                inv.number_electronic, inv.partner_id.vat,
                                inv.date_issuance,
                                tipo, detalle_mensaje, inv.company_id.vat,
                                inv.consecutive_number_receiver,
                                inv.amount_tax_electronic_invoice,
                                inv.amount_total_electronic_invoice,
                                inv.company_id.activity_id.code,
                                '01')

                            xml_firmado = api_facturae.sign_xml(
                                inv.company_id.sudo().signature,
                                inv.company_id.sudo().frm_pin, xml)

                            inv.fname_xml_comprobante = tipo_documento + '_' + inv.number_electronic + '.xml'
                            self.env['ir.attachment'].sudo().create({'name': inv.fname_xml_comprobante,
                                                                     'type': 'binary',
                                                                     'datas': base64.b64encode(xml_firmado),
                                                                     'res_model': inv._name,
                                                                     'res_id': inv.id,
                                                                     'res_field': 'xml_comprobante',
                                                                     'res_name': inv.fname_xml_comprobante,
                                                                     'mimetype': 'text/xml'})
                            inv.tipo_documento = tipo_documento

                            if inv.state_tributacion != 'procesando':

                                env = inv.company_id.frm_ws_ambiente
                                token_m_h = api_facturae.get_token_hacienda(
                                    inv, inv.company_id.frm_ws_ambiente)

                                response_json = api_facturae.send_message(
                                    inv, api_facturae.get_time_hacienda(),
                                    xml_firmado,
                                    token_m_h, env)
                                status = response_json.get('status')

                                if 200 <= status <= 299:
                                    inv.state_tributacion = 'procesando'
                                else:
                                    inv.state_tributacion = 'error'
                                    _logger.error(
                                        'E-INV CR - Invoice: %s  Error sending Acceptance Message: %s',
                                        inv.number_electronic,
                                        response_json.get('text'))

                                if inv.state_tributacion == 'procesando':
                                    token_m_h = api_facturae.get_token_hacienda(
                                        inv, inv.company_id.frm_ws_ambiente)

                                    if not token_m_h:
                                        _logger.error(
                                            'E-INV CR - Send Acceptance Message - HALTED - Failed to get token')
                                        return

                                    _logger.debug('E-INV CR - send_mrs_to_hacienda - 013')

                                    response_json = api_facturae.consulta_clave(
                                        inv.number_electronic + '-' + inv.consecutive_number_receiver,
                                        token_m_h,
                                        inv.company_id.frm_ws_ambiente)
                                    status = response_json['status']

                                    if status == 200:
                                        # Without a state yet it stays as sent: Hacienda has it
                                        inv.state_tributacion = response_json.get(
                                            'ind-estado') or 'procesando'
                                        # inv.xml_respuesta_tributacion = response_json.get('respuesta-xml')
                                        inv.fname_xml_respuesta_tributacion = 'ACH_' + \
                                                                              inv.number_electronic + '-' + \
                                                                              inv.consecutive_number_receiver + '.xml'
                                        # file_name used to avoid: E501 line too long
                                        file_name = inv.fname_xml_respuesta_tributacion
                                        inv.write({
                                            'xml_respuesta_tributacion': response_json.get('respuesta-xml'),
                                            'fname_xml_respuesta_tributacion': file_name
                                        })

                                        _logger.info(
                                            'E-INV CR - Estado Documento: %s',
                                            inv.state_tributacion)

                                        message_description += Markup(_('<p><b>Ha enviado Mensaje de Receptor</b>')) + \
                                                               Markup(_('<br /><b>Documento: </b>')) + inv.number_electronic + \
                                                               Markup(_('<br /><b>Consecutivo de mensaje: </b>')) + \
                                                               inv.consecutive_number_receiver + \
                                                               Markup(_('<br/><b>Mensaje indicado:</b>')) \
                                                               + detalle_mensaje + Markup('</p>')

                                        # inv, not self: this loops over several invoices
                                        inv.message_post(
                                            body=message_description)

                                        _logger.info('E-INV CR - Document Status: %s', inv.state_tributacion)

                                    elif status == 400:
                                        inv.state_tributacion = 'ne'
                                        _logger.warning(
                                            'E-INV CR - Document Acceptance: %s not found in Hacienda.',
                                            inv.number_electronic + '-' + inv.consecutive_number_receiver)
                                    else:
                                        _logger.error(
                                            _('E-INV CR - Unexpected error in Send Acceptance File - Aborting'))
                                        return

    @api.model
    # cron Job that verifies if the invoices are Validated at Tributación
    def _check_hacienda_for_invoices(self, max_invoices=10):
        for company in self.env['res.company'].search([('frm_ws_ambiente', '!=', 'disabled')]):
            self.with_company(company)._check_hacienda_for_invoices_company(company, max_invoices)

    def _check_hacienda_for_invoices_company(self, company, max_invoices=10):
        out_invoices = self.env['account.move'].search(
            [('move_type', 'in', ('out_invoice', 'out_refund')),
             ('state', '=', 'posted'),
             ('company_id', '=', company.id),
             ('state_tributacion', 'in', ('recibido', 'procesando', 'ne'))],  # , 'error'
            order='einvoice_checked_at asc nulls first, id', limit=max_invoices)

        in_invoices = self.env['account.move'].search(
            [('move_type', '=', 'in_invoice'),
             ('tipo_documento', '=', 'FEC'),
             ('state', '=', 'posted'),
             ('company_id', '=', company.id),
             ('state_tributacion', 'in', ('procesando', 'ne', 'error'))],
            order='einvoice_checked_at asc nulls first, id', limit=max_invoices)

        invoices = out_invoices | in_invoices

        total_invoices = len(invoices)
        current_invoice = 0

        _logger.info('E-INV CR - Inquiry Treasury - Invoices to Verify: %s', total_invoices)

        for i in invoices:
            try:
                current_invoice += 1
                i.einvoice_checked_at = fields.Datetime.now()
                estado_m_h = None
                _logger.info(_('E-INV CR - Consult Hacienda - Invoice %s / %s  -  number:%s'),
                             current_invoice, total_invoices, i.number_electronic)

                token_m_h = api_facturae.get_token_hacienda(i, i.company_id.frm_ws_ambiente)

                if not token_m_h:
                    _logger.error('E-INV CR - Consult Hacienda - HALTED - Failed to get token')
                    return

                if not i.xml_comprobante:
                    if i.state_tributacion != 'error':
                        i._cr_einvoice_fail(_('The document has no signed XML. Press "Retry Sending" to '
                                              'build it again.'))
                    _logger.warning('E-INV CR - Document: %s has no XML document. Status %s',
                                    i.number_electronic, 'error')
                    continue

                if not i.number_electronic or len(i.number_electronic) != 50:
                    if i.state_tributacion != 'error':
                        i._cr_einvoice_fail(_('The electronic key "%s" does not have 50 digits.',
                                              i.number_electronic or ''))
                    _logger.warning('E-INV CR - Document: %s does not comply with the electronic number format. Status: %s',
                                    i.number, 'error')
                    continue

                response_json = api_facturae.consulta_clave(i.number_electronic,
                                                            token_m_h,
                                                            i.company_id.frm_ws_ambiente)
                status = response_json['status']

                if status == 200:
                    estado_m_h = response_json.get('ind-estado')
                    _logger.info('E-INV CR - Document Status: %s', estado_m_h)
                    if not estado_m_h:
                        if i.state_tributacion in ('ne', 'error'):
                            # Hacienda has it after all: it can no longer be treated as never received
                            i.write({'state_tributacion': 'procesando', 'error_count': 0, 'einvoice_check_count': 0})
                        elif i.state_tributacion in EINVOICE_IN_PROCESS_STATES:
                            i.einvoice_check_count += 1
                            if i.einvoice_check_count >= MAX_SEND_ATTEMPTS and not i.einvoice_error_detail:
                                i._cr_einvoice_tell_still_processing(_(
                                    'Hacienda answers without a state after %s checks.', i.einvoice_check_count))
                        continue
                elif status == 400:
                    estado_m_h = response_json.get('ind-estado')
                    _logger.warning('E-INV CR - Document: %s not found in Hacienda. Status: %s',
                                    i.number_electronic, estado_m_h)
                    if i.state_tributacion not in EINVOICE_IN_PROCESS_STATES:
                        # A send that failed stays in 'error', where it can be sent again
                        if i.state_tributacion != 'error':
                            i.state_tributacion = 'ne'
                        continue
                    # Hacienda took it and does not list it yet
                    estado_m_h = 'procesando'
                elif status in api_facturae.QUERY_NOT_ANSWERED:
                    # Nothing about the document: it keeps its state, and the company is told when it goes on
                    if i.state_tributacion in EINVOICE_IN_PROCESS_STATES:
                        i.einvoice_check_count += 1
                        if i.einvoice_check_count >= MAX_SEND_ATTEMPTS and not i.einvoice_error_detail:
                            i._cr_einvoice_tell_still_processing(_(
                                'The query to Hacienda keeps failing: %s', response_json.get('text')))
                    continue
                else:
                    _logger.error('E-INV CR - Unexpected error in query Hacienda - Aborting')
                    return

                if estado_m_h not in ('rechazado', 'error'):
                    # A rejection is written below with Hacienda's detail, so the alert carries it; an "error" answer
                    # is retried below and only becomes 'error' when it keeps failing.
                    i.state_tributacion = estado_m_h

                if estado_m_h == 'aceptado':
                    api_facturae.store_hacienda_answer(i, response_json.get('respuesta-xml'))

                    if i.tipo_documento != 'FEC' and i.partner_id and i.partner_id.email:
                        # The template the database uses for this document (invoice or credit note, or a
                        # localization's own), not always Odoo's invoice one
                        email_template = i._get_mail_template()
                        domain = [('res_model', '=', i._name),
                                  ('res_id', '=', i.id),
                                  ('res_field', '=', 'xml_comprobante'),
                                  ('name', '=', i.tipo_documento + '_' + i.number_electronic + '.xml')]
                        attachment = self.env['ir.attachment'].sudo().search(domain, limit=1)
                        if attachment:
                            attachment.name = i.fname_xml_comprobante

                            domain_resp = [('res_model', '=', i._name),
                                           ('res_id', '=', i.id),
                                           ('res_field', '=', 'xml_respuesta_tributacion'),
                                           ('name', '=', 'AHC_' + i.number_electronic + '.xml')]
                            attachment_resp = self.env['ir.attachment'].sudo().search(domain_resp, limit=1)

                            if attachment_resp:
                                attachment_resp.name = i.fname_xml_respuesta_tributacion

                                attach_copy = attachment.copy()
                                attach_resp_copy = attachment_resp.copy()
                                # The XMLs go with this e-mail only: the template is shared, so it is left untouched
                                email_template.with_context(type='binary', default_type='binary').send_mail(
                                    i.id, raise_exception=False, force_send=True,
                                    email_values={'attachment_ids': [(4, attach_copy.id), (4, attach_resp_copy.id)]})

                elif estado_m_h == 'firma_invalida':
                    if i.error_count > 10:
                        api_facturae.store_hacienda_answer(i, response_json.get('respuesta-xml'))
                        i.state_email = 'fe_error'
                        _logger.info(_('email not sent - invoice rejected'))
                    else:
                        i.error_count += 1
                        i.state_tributacion = 'procesando'

                elif estado_m_h == 'rechazado':
                    i.state_email = 'fe_error'
                    api_facturae.store_hacienda_answer(i, response_json.get('respuesta-xml'))
                    xml_errors = api_facturae.rejection_detail(response_json.get('respuesta-xml'))
                    i.write({'state_tributacion': 'rechazado',
                             'einvoice_error_detail': xml_errors or _(
                                 'Hacienda rejected the document without a detail. See its answer XML.')})
                    i.message_post(subject='Error', body=xml_errors)
                else:
                    if estado_m_h in EINVOICE_IN_PROCESS_STATES:
                        i.einvoice_check_count += 1
                        i.error_count = 0
                        i.state_tributacion = 'procesando'
                        if i.einvoice_check_count >= MAX_SEND_ATTEMPTS and not i.einvoice_error_detail:
                            i._cr_einvoice_tell_still_processing(_(
                                'Hacienda keeps answering "%(state)s" for the document after %(count)s checks.',
                                state=estado_m_h, count=i.einvoice_check_count))
                    elif i.error_count >= MAX_SEND_ATTEMPTS:
                        i._cr_einvoice_fail(_('Hacienda keeps answering "%(state)s" for the document after '
                                              '%(count)s checks.', state=estado_m_h, count=i.error_count))
                    elif i.state_tributacion in EINVOICE_IN_PROCESS_STATES:
                        # Hacienda has it: it stays so until the errors keep coming
                        i.error_count += 1
                    elif i.error_count < 4:
                        i.error_count += 1
                        i.state_tributacion = 'procesando'
                    else:
                        i.error_count += 1
                        i.state_tributacion = ''
                    # doc.state_tributacion = 'no_encontrado'
                    _logger.error('E-INV CR - Query Hacienda - Invoice not found: %s  -  '
                                  'Hacienda Status: %s', i.number_electronic, estado_m_h)
            except api_facturae.HaciendaUnavailable as error:
                # Hacienda is down: the documents keep their state and are checked on the next run.
                _logger.warning('E-INV CR - Consult Hacienda - HALTED - %s', error)
                return
            except Exception as error:
                if i.state_tributacion == 'aceptado':
                    _logger.exception('E-INV CR - %s was accepted; what follows the acceptance failed',
                                      i.number_electronic)
                    continue
                if i.state_tributacion in EINVOICE_IN_PROCESS_STATES and \
                        estado_m_h in (None, *EINVOICE_IN_PROCESS_STATES):
                    _logger.exception('E-INV CR - %s keeps its state: the query failed', i.number_electronic)
                    i.einvoice_check_count += 1
                    if i.einvoice_check_count >= MAX_SEND_ATTEMPTS and not i.einvoice_error_detail:
                        i._cr_einvoice_tell_still_processing(_('The query to Hacienda keeps failing: %s', error))
                    continue
                i._cr_einvoice_fail(_('Warning!.\n Error in _check_hacienda_for_invoices: ') + str(error))
                continue

    def action_check_hacienda(self):
        api_facturae.check_einvoice_sender(self.env)
        if self.company_id.frm_ws_ambiente != 'disabled':
            for inv in self:
                token_m_h = api_facturae.get_token_hacienda(inv, inv.company_id.frm_ws_ambiente)
                api_facturae.consulta_documentos(self, inv, self.company_id.frm_ws_ambiente, token_m_h, False, False)

    @api.model
    def _check_hacienda_for_mrs(self, max_invoices=10):  # cron
        for company in self.env['res.company'].search([('frm_ws_ambiente', '!=', 'disabled')]):
            self.with_company(company)._check_hacienda_for_mrs_company(company, max_invoices)

    def _check_hacienda_for_mrs_company(self, company, max_invoices=10):
        invoices = self.env['account.move'].search(
            [('move_type', 'in', ('in_invoice', 'in_refund')),
             ('tipo_documento', '!=', 'FEC'),
             ('state', '=', 'posted'),
             ('company_id', '=', company.id),
             ('xml_supplier_approval', '!=', False),
             ('state_invoice_partner', '!=', False),
             ('state_tributacion', 'not in', ('aceptado', 'rechazado', 'error', 'na'))],
            limit=max_invoices)
        total_invoices = len(invoices)
        current_invoice = 0

        for inv in invoices:
            # CWong: esto no debe llamarse porque cargaría de nuevo los impuestos y ya se pusieron como debería
            # if not i.amount_total_electronic_invoice:
            #     i.charge_xml_data()
            current_invoice += 1
            _logger.info('_check_hacienda_for_mrs - Invoice %s / %s  -  number:%s',
                         current_invoice, total_invoices, inv.number_electronic)
            inv.send_mrs_to_hacienda()

    def action_create_fec(self):
        api_facturae.check_einvoice_sender(self.env)
        if not self.company_id.frm_ws_ambiente == 'disabled':
            self.generate_and_send_invoices(self)
        else:
            raise UserError(_('Hacienda API is disabled in company'))

    @api.model
    def _send_invoices_to_hacienda(self, max_invoices=10):  # cron
        _logger.debug('E-INV CR - Ejecutando _send_invoices_to_hacienda')
        for company in self.env['res.company'].search([]):
            if company.frm_ws_ambiente != 'disabled':
                unconfirmed = self.with_company(company).search([
                    ('company_id', '=', company.id), ('state', '=', 'posted'), ('einvoice_resend', '=', True),
                ], order='einvoice_checked_at asc nulls first, id', limit=max_invoices)
                unconfirmed._cr_einvoice_resend_unconfirmed()
            days_left = company.get_days_left()
            invoices = self.with_company(company).env['account.move'].search(
                [('move_type', 'in', ['out_invoice', 'out_refund']),
                 ('state', '=', 'posted'),
                 ('number_electronic', '!=', False),
                 ('invoice_date', '>=', '2019-07-01'),
                 ('company_id', '=', company.id),
                 '|', ('state_tributacion', '=', False),
                 ('state_tributacion', '=', 'ne')], order='id asc',
                limit=max_invoices)
            if days_left >= 0:
                self.with_company(company).generate_and_send_invoices(invoices)
            else:
                message = company.get_message_to_send()
                if not company.date_expiration_sign:
                    # the key or its PIN could not be read: once fixed in the company, they go out by themselves
                    told = invoices.filtered_domain([('einvoice_error_detail', '=', message)])
                    try:
                        with self.env.cr.savepoint():
                            (invoices - told).write({'einvoice_error_detail': message})
                            if invoices and not told and invoices[0]._cr_einvoice_alerts_apply():
                                invoices[0]._cr_einvoice_alert()
                    except Exception:
                        # tried again on the next run; the other companies' documents still go out
                        _logger.exception('E-INV CR - could not alert %s about its signing key', company.name)
                    continue
                for inv in invoices:
                    inv.message_post(
                        body=message,
                        subject=_('IMPORTANT NOTICE!!'),
                        message_type='notification',
                        parent_id=False,
                    )
                    inv.write({'einvoice_error_detail': message, 'state_tributacion': 'error'})
        _logger.info('E-INV CR - _send_invoices_to_hacienda - Completed Successfully')

    def _cr_einvoice_resend_unconfirmed(self):
        """Send again the signed XML of a document marked "processing" that Hacienda may never have got. It keeps that
        state, so it cannot be cancelled meanwhile, until Hacienda says it does not take it."""
        for inv in self:
            if inv.state_tributacion != 'procesando' or not inv.xml_comprobante:
                inv.einvoice_resend = False
                continue
            inv.einvoice_checked_at = fields.Datetime.now()
            try:
                token = api_facturae.get_token_hacienda(inv, inv.company_id.frm_ws_ambiente)
                answer = api_facturae.send_xml_fe(inv, token, inv.date_issuance,
                                                  base64.b64decode(inv.xml_comprobante),
                                                  inv.company_id.frm_ws_ambiente)
            except Exception:
                _logger.exception('E-INV CR - %s could not be sent again, tried later', inv.number_electronic)
                continue
            status, text = answer.get('status'), answer.get('text') or ''
            if 200 <= status <= 299 or 'ya fue recibido anteriormente' in text:
                inv.einvoice_resend = False
            elif status == 400:
                try:
                    known = api_facturae.consulta_clave(inv.number_electronic, token,
                                                        inv.company_id.frm_ws_ambiente).get('status')
                except Exception:
                    _logger.exception('E-INV CR - %s could not be checked, tried later', inv.number_electronic)
                    continue
                if known == 200:
                    inv.einvoice_resend = False
                elif known == 400:
                    inv.einvoice_resend = False
                    inv._cr_einvoice_fail(text or _('Hacienda refused the document (HTTP %s).', status),
                                          state='error' if inv.tipo_documento == 'FEC' else 'ne')

    def generate_and_send_invoice(self):
        api_facturae.check_einvoice_sender(self.env)
        days_left = self.company_id.get_days_left()
        if days_left >= 0:
            self.generate_and_send_invoices(self)
        else:
            message = self.company_id.get_message_to_send()
            self.message_post(body=message,
                              subject=_('IMPORTANT NOTICE!!'),
                              message_type='notification',
                              parent_id=False)
        _logger.info('E-INV CR - _send_invoices_to_hacienda - Completed Successfully')

    def generate_and_send_invoices(self, invoices):
        api_facturae.check_einvoice_sender(self.env)
        def cleanhtml(raw_html):
            CLEANR = re.compile('<.*?>') 
            cleantext = re.sub(CLEANR, '', raw_html)
            return cleantext
        total_invoices = len(invoices)
        current_invoice = 0

        for inv in invoices:
            try:
                if inv.company_id.frm_ws_ambiente == 'disabled':
                    continue
                current_invoice += 1
                days_left = inv.company_id.get_days_left()
                message = inv.company_id.get_message_to_send()

                if days_left <= inv.company_id.range_days:
                    inv.message_post(
                        body=message,
                        subject=_('IMPORTANT NOTICE!!'),
                        message_type='notification',
                        parent_id=False,
                    )

                if not inv.sequence or not inv.sequence.isdigit():  # or (len(inv.number) == 10):
                    inv.state_tributacion = 'na'
                    _logger.info('E-INV CR - Ignored invoice:%s', inv.name)
                    continue

                _logger.debug('generate_and_send_invoices - Invoice %s / %s  -  number:%s',
                                current_invoice, total_invoices, inv.number_electronic)

                if not inv.xml_comprobante or (inv.tipo_documento == 'FEC' and inv.state_tributacion == 'rechazado'):

                    # The XML takes the exoneration from the customer: a document posted before a field became
                    # required (or whose customer changed since) says what is missing instead of failing to build.
                    missing = inv.show_exoneration and inv._cr_exoneration_missing_fields()
                    if missing:
                        inv._cr_einvoice_fail(
                            _('With fiscal position "%s" the following customer fields are required: %s')
                            % (EXONERATION_FISCAL_POSITION, ", ".join(missing)))
                        continue

                    # The FEC refers by default to the supplier's own document, whose number Hacienda requires (-131
                    # "Numero" is mandatory; the XSD, which marks it optional, is not what it enforces) and is not made
                    # up. It is checked here, before a rejected FEC takes a new sequence, so a document left without it
                    # keeps its key and its XML for the retry.
                    if (inv.tipo_documento == 'FEC' and not (inv.reference_code_id and inv.reference_document_id)
                            and not (inv.ref or '').strip()):
                        inv._cr_einvoice_fail(_(
                            'The purchase electronic invoice (FEC) refers to the supplier\'s own document: fill the '
                            '"Bill Reference" field with its number before issuing it. Hacienda rejects the document '
                            'without it.'))
                        continue

                    shared_discounts, negative_ids, negative_error = inv._cr_einvoice_negative_lines()
                    shared_codes = {} if negative_error else inv._cr_einvoice_shared_by_code(
                        shared_discounts, negative_ids)
                    if negative_error:
                        inv._cr_einvoice_fail(negative_error)
                        continue
                    refunded = inv._iva_devuelto_product()
                    # other charges and the refunded VAT go outside the detail, so they do not make one
                    detail = inv.invoice_line_ids.filtered(
                        lambda ln: ln.display_type == 'product' and (not ln.product_id or (
                            ln.product_id != refunded and ln.product_id.categ_id.name != 'Otros Cargos')))
                    if detail and not any(line._cr_einvoice_has_amount() for line in detail):
                        inv._cr_einvoice_fail(_('No line of the document has an amount: Hacienda takes no document '
                                                'without detail, so it is not sent.'))
                        continue

                    if inv.tipo_documento == 'FEC' and inv.state_tributacion == 'rechazado':
                        msg_body = _('Another FEC is being sent because the previous one was rejected by Hacienda. ')
                        msg_body += _('Attached the previous XMLs. Previous key: ')
                        inv.message_post(body=msg_body + inv.number_electronic,
                                            subject=_('Sending a second FEC'),
                                            message_type='notification',
                                            parent_id=False,
                                            attachments=[[inv.fname_xml_respuesta_tributacion,
                                                        inv.fname_xml_respuesta_tributacion],
                                                        [inv.fname_xml_comprobante,
                                                        inv.fname_xml_comprobante]])

                        sequence = inv.company_id.FEC_sequence_id.next_by_id()
                        response_json = api_facturae.get_clave_hacienda(inv,
                                                                        inv.tipo_documento,
                                                                        sequence,
                                                                        inv.journal_id.sucursal,
                                                                        inv.journal_id.terminal,
                                                                        inv._cr_einvoice_situation())

                        inv.number_electronic = response_json.get('clave')
                        inv.sequence = response_json.get('consecutivo')

                    now_utc = datetime.datetime.now(pytz.timezone('UTC'))
                    now_cr = now_utc.astimezone(pytz.timezone('America/Costa_Rica'))
                    dia = inv.number_electronic[3:5]  # '%02d' % now_cr.day,
                    mes = inv.number_electronic[5:7]  # '%02d' % now_cr.month,
                    anno = inv.number_electronic[7:9]  # str(now_cr.year)[2:4],

                    if inv.cr_offline_sale_datetime:
                        # sold without a connection: the time of the sale, not the time it is sent
                        now_cr = pytz.utc.localize(inv.cr_offline_sale_datetime).astimezone(
                            pytz.timezone('America/Costa_Rica'))

                    date_cr = now_cr.strftime("20" + anno + "-" + mes + "-" + dia + "T%H:%M:%S-06:00")

                    inv.date_issuance = date_cr

                    numero_documento_referencia = False
                    fecha_emision_referencia = False
                    codigo_referencia = False
                    tipo_documento_referencia = False
                    razon_referencia = False
                    currency = inv.currency_id
                    invoice_comments = escape(cleanhtml(inv.narration)) if inv.narration else ''

                    if (inv.invoice_id or inv.not_loaded_invoice) and \
                        inv.reference_code_id and inv.reference_document_id:
                        if inv.invoice_id:
                            if inv.invoice_id.number_electronic:
                                numero_documento_referencia = inv.invoice_id.number_electronic
                                invoice_issue_date = datetime.datetime.fromisoformat(inv.invoice_id.date_issuance) if inv.invoice_id.date_issuance else inv.invoice_id.date
                                fecha_emision_referencia = invoice_issue_date.strftime("%Y-%m-%d") + "T12:00:00-06:00"
                            else:
                                numero_documento_referencia = inv.invoice_id and \
                                    re.sub('[^0-9]+', '', inv.invoice_id.sequence).rjust(50, '0') or '0000000'
                                invoice_date = datetime.datetime.strptime(inv.invoice_id and
                                                                            inv.invoice_id.invoice_date or
                                                                            '2018-08-30', "%Y-%m-%d")
                                fecha_emision_referencia = invoice_date.strftime("%Y-%m-%d") + "T12:00:00-06:00"
                        else:
                            numero_documento_referencia = inv.not_loaded_invoice
                            fecha_emision_referencia = inv.not_loaded_invoice_date.strftime("%Y-%m-%d")
                            fecha_emision_referencia += "T12:00:00-06:00"
                        tipo_documento_referencia = inv.reference_document_id.code
                        codigo_referencia = inv.reference_code_id.code
                        razon_referencia = inv.reference_code_id.name
                    if not inv.invoice_id and not inv.not_loaded_invoice and inv.reference_code_id:
                        tipo_documento_referencia = inv.reference_document_id.code
                        fecha_emision_referencia = inv.invoice_date.strftime("%Y-%m-%d") + "T12:00:00-06:00"
                        numero_documento_referencia = inv.ref
                        codigo_referencia = inv.reference_code_id.code
                        razon_referencia = f"{inv.reference_code_id.name} - {inv.reference_document_id.name}"
                    if inv.tipo_documento == 'FEC' and not tipo_documento_referencia:
                        # v4.4: <InformacionReferencia> is required on the FEC (the XSD has no minOccurs="0"), and the
                        # user rarely fills it. By default the FEC refers to the supplier's own document: type 99
                        # "Otros" described in TipoDocRefOTRO, code 04 "Referencia a otro documento". A reference the
                        # user chose (the branches above) is kept.
                        reference_code = self.env.ref('cr_electronic_invoice.ReferenceCode_4')
                        tipo_documento_referencia = '99'
                        inv.reference_document_other = inv.reference_document_other or FEC_REFERENCE_DOCUMENT_OTHER
                        numero_documento_referencia = (inv.ref or '').strip()[:50]
                        invoice_date = inv.invoice_date or fields.Date.context_today(inv)
                        fecha_emision_referencia = invoice_date.strftime("%Y-%m-%d") + "T12:00:00-06:00"
                        codigo_referencia = reference_code.code
                        razon_referencia = f"{reference_code.name} - {FEC_REFERENCE_DOCUMENT_OTHER}"

                    if inv.invoice_payment_term_id:
                        sale_conditions = inv.invoice_payment_term_id.sale_conditions_id and \
                            inv.invoice_payment_term_id.sale_conditions_id.code or '01'
                    else:
                        sale_conditions = '01'

                    # Validate if invoice currency is the same as the company currency
                    if currency.name == self.company_id.currency_id.name:
                        currency_rate = 1
                    else:
                        # Use the rate actually posted on this document (editable by the user, e.g. to correct
                        # it on a NC) instead of today's generic currency-table rate; fall back to the latter
                        # only for old records where invoice_currency_rate wasn't backfilled.
                        currency_rate = round(1.0 / inv.invoice_currency_rate, 5) if inv.invoice_currency_rate \
                            else round(1.0 / currency.rate, 5)

                    # Generamos las líneas de la factura
                    lines = dict([])
                    otros_cargos = dict([])
                    otros_cargos_id = 0
                    line_number = 0
                    total_otros_cargos = 0.0
                    total_iva_devuelto = 0.0
                    total_servicio_salon = 0.0
                    total_servicio_gravado = 0.0
                    total_servicio_exento = 0.0
                    total_servicio_exonerado = 0.0
                    total_mercaderia_gravado = 0.0
                    total_mercaderia_exento = 0.0
                    total_mercaderia_exonerado = 0.0
                    total_servicio_no_sujeto = 0.0
                    total_mercaderia_no_sujeto = 0.0
                    total_descuento = 0.0
                    total_impuestos = 0.0
                    base_subtotal = 0.0
                    _old_rate_exoneration = False
                    cabys_error_msg = False

                    for inv_line in inv.invoice_line_ids:
                        if inv_line.display_type not in ('products'):  # skip sections and notes
                            continue
                        if inv_line.id in negative_ids:  # sent as a discount of the positive lines
                            continue
                        if not inv_line._cr_einvoice_has_amount():
                            continue

                        # Revisamos si está línea es de Otros Cargos
                        if inv_line.product_id and inv_line.product_id == inv._iva_devuelto_product():
                            total_iva_devuelto = -inv_line.price_total

                        elif inv_line.product_id and inv_line.product_id.categ_id.name == 'Otros Cargos':
                            otros_cargos_id += 1
                            otros_cargos[otros_cargos_id] = {
                                'TipoDocumento': inv_line.product_id.default_code,
                                'Detalle': escape(inv_line.name[:150]),
                                'MontoCargo': inv_line.price_total
                            }
                            if inv_line.third_party_id:
                                otros_cargos[otros_cargos_id]['NombreTercero'] = inv_line.third_party_id.name

                                if inv_line.third_party_id.vat:
                                    otros_cargos[otros_cargos_id]['NumeroIdentidadTercero'] = \
                                        inv_line.third_party_id.vat

                            total_otros_cargos += inv_line.price_total

                        else:
                            line_number += 1
                            price = inv_line.price_unit
                            quantity = inv_line.quantity
                            if not quantity:
                                continue

                            line_taxes = inv_line.tax_ids.compute_all(
                                price, currency, 1,
                                product=inv_line.product_id,
                                partner=inv_line.move_id.partner_id)

                            price_unit = round(line_taxes['total_excluded'], 5)

                            base_line = round(price_unit * quantity, 5)
                            descuento = inv_line.discount and round(
                                price_unit * quantity * inv_line.discount / 100.0,
                                5) or 0.0

                            shared = shared_discounts.get(inv_line.id, 0.0)
                            subtotal_line = round(base_line - descuento - shared, 5) or 0.0  # never "-0.0"

                            detalle_linea = (inv_line.name or '')[:160].replace('"', '')

                            line = {
                                "cantidad": quantity,
                                "detalle": escape(detalle_linea),
                                "precioUnitario": price_unit,
                                "montoTotal": base_line,
                                "subtotal": subtotal_line,
                                "BaseImponible": subtotal_line,
                                "unidadMedida": inv_line.product_uom_id and inv_line.product_uom_id.code or 'Sp',
                                "tipoTransaccion": inv_line.transaction_type or '01',
                            }

                            if inv_line.product_id:
                                line["codigo"] = inv_line.product_id.default_code or ''
                                line["codigoProducto"] = inv_line.product_id.code or ''

                            cabys = inv_line._cr_cabys_code()
                            if not cabys:
                                cabys_error_msg = _('Warning!.\nLine without CABYS code: %s') % inv_line.name
                                continue
                            line["codigoCabys"] = cabys

                            if inv.tipo_documento == 'FEE' and inv_line.tariff_head:
                                line["partidaArancelaria"] = inv_line.tariff_head

                            if inv_line.discount and price_unit > 0:
                                total_descuento += descuento
                                line["montoDescuento"] = descuento
                                # Without a code, a discount is a commercial one (07), also on a whole line: 01
                                # "Descuento por regalía" is only for a 100 % discount (-518) and then Hacienda
                                # wants the VAT of the full amount, assumed by the issuer (-45).
                                line["codigoDescuento"] = inv_line.discount_code_id.code or DEFAULT_DISCOUNT_CODE
                                if inv_line.discount_code_id.code == "99":
                                    line["codigoDescuentoOTRO"] = escape((inv_line.other_discount_code or '')[:100])
                                    line["naturalezaDescuento"] = escape((inv_line.other_discount_code or '')[:80])
                                else:
                                    line["naturalezaDescuento"] = (
                                        inv_line.discount_code_id.name or DEFAULT_DISCOUNT_NATURE)
                                line["porcentajeDescuento"] = inv_line.discount or 0.0

                            if shared:
                                total_descuento += shared
                                for code, nature, other, amount in shared_codes[inv_line.id]:
                                    # 99 describes itself: two of them are never added together
                                    if line.get("codigoDescuento") == code and code != '99':
                                        line["montoDescuento"] = round(line["montoDescuento"] + amount, 5)
                                        continue
                                    block = {"montoDescuento": amount, "codigoDescuento": code,
                                             "naturalezaDescuento": nature}
                                    if other:
                                        block["codigoDescuentoOTRO"] = other
                                    if line.get("montoDescuento"):
                                        # Its own discount has another code: this one goes in a block of its own
                                        line.setdefault("descuentosAdicionales", []).append(block)
                                    else:
                                        line.update(block)

                            # Se generan los impuestos
                            taxes = dict([])
                            _line_tax = 0.0
                            _tax_exoneration = False
                            _percentage_exoneration = 0
                            if inv_line.tax_ids:
                                tax_index = 0

                                taxes_lookup = {}
                                for i in inv_line.tax_ids:
                                    if i.has_exoneration:
                                        _tax_exoneration = True
                                        _tax_rate = i.tax_root.amount
                                        _tax_exoneration_rate = min(i.percentage_exoneration, _tax_rate)
                                        _percentage_exoneration = _tax_exoneration_rate / _tax_rate
                                        taxes_lookup[i.id] = {'tax_code': i.tax_root.tax_code,
                                                                'tarifa': _tax_rate,
                                                                'iva_tax_desc': i.tax_root.iva_tax_desc,
                                                                'iva_tax_code': i.tax_root.iva_tax_code,
                                                                'exoneration_percentage': _tax_exoneration_rate,
                                                                'amount_exoneration': i.amount}
                                    else:
                                        taxes_lookup[i.id] = {'tax_code': i.tax_code,
                                                                'tarifa': i.amount,
                                                                'iva_tax_desc': i.iva_tax_desc,
                                                                'iva_tax_code': i.iva_tax_code}

                                for i in line_taxes['taxes']:
                                    if taxes_lookup[i['id']]['tax_code'] == 'service':
                                        total_servicio_salon += round(
                                            subtotal_line * taxes_lookup[i['id']]['tarifa'] / 100, 5)

                                    elif taxes_lookup[i['id']]['tax_code'] != '00':
                                        tax_index += 1
                                        tax_amount = round(subtotal_line * taxes_lookup[i['id']]['tarifa'] / 100, 5)
                                        _line_tax += tax_amount
                                        tax = {
                                            'codigo': taxes_lookup[i['id']]['tax_code'],
                                            'tarifa': taxes_lookup[i['id']]['tarifa'],
                                            'monto': tax_amount,
                                            'iva_tax_desc': taxes_lookup[i['id']]['iva_tax_desc'],
                                            'iva_tax_code': taxes_lookup[i['id']]['iva_tax_code'],
                                        }
                                        # Se genera la exoneración si existe para este impuesto
                                        exoneration_percentage = taxes_lookup[i['id']].get('exoneration_percentage')
                                        if exoneration_percentage is not None:
                                            _tax_amount_exoneration = round(subtotal_line *
                                                                            exoneration_percentage / 100, 5)

                                            _line_tax -= _tax_amount_exoneration

                                            tax["exoneracion"] = {
                                                "montoImpuesto": _tax_amount_exoneration,
                                                # Hacienda takes up to 2 decimals (half of 13 % is 6.5)
                                                "tarifaExonerada": int(exoneration_percentage)
                                                if float(exoneration_percentage).is_integer()
                                                else float_round(exoneration_percentage, 2)
                                            }

                                        taxes[tax_index] = tax

                                line["impuesto"] = taxes
                                line["impuestoNeto"] = round(_line_tax, 5)

                            # Si no hay product_uom_id se asume como Servicio.
                            # 19-port: uom.uom.category_id / the uom.category model
                            # were removed - Odoo 19 replaced UoM categories with a
                            # self-referencing relative_uom_id tree with no
                            # "category name" left to check. product.type == 'service'
                            # is the actual, still-present flag for this distinction.
                            # The exonerated part is rounded once and the taxed part is the rest, so both add up
                            # to the line exactly: two halves rounded on their own lose a digit and Hacienda
                            # rejects TotalVenta - TotalDescuentos != TotalVentaNeta (-53).
                            exonerated_part = _tax_exoneration and round(base_line * _percentage_exoneration, 5)
                            taxed_part = round(base_line - exonerated_part, 5)
                            # A line whose only VAT is tarifa 01 (0 %, art. 32 RLIVA) is "no sujeto" for Hacienda:
                            # summed as taxed, it is rejected with -111, -483 and -485. The export invoice (FEE)
                            # has no such totals: there it stays taxed.
                            no_sujeto = inv.tipo_documento != 'FEE' and bool(taxes) and not _tax_exoneration and all(
                                tax['codigo'] == '01' and tax['iva_tax_code'] == '01' for tax in taxes.values())
                            if not inv_line.product_uom_id or \
                                inv_line.product_id.type == 'service':
                                if no_sujeto:
                                    total_servicio_no_sujeto += base_line
                                elif taxes:
                                    if _tax_exoneration:
                                        total_servicio_gravado += taxed_part
                                        total_servicio_exonerado += exonerated_part

                                    else:
                                        total_servicio_gravado += base_line

                                    total_impuestos += _line_tax
                                else:
                                    total_servicio_exento += base_line
                            else:
                                if no_sujeto:
                                    total_mercaderia_no_sujeto += base_line
                                elif taxes:
                                    if _tax_exoneration:
                                        total_mercaderia_gravado += taxed_part
                                        total_mercaderia_exonerado += exonerated_part

                                    else:
                                        total_mercaderia_gravado += base_line

                                    total_impuestos += _line_tax
                                else:
                                    total_mercaderia_exento += base_line

                            base_subtotal += subtotal_line

                            line["montoTotalLinea"] = round(subtotal_line + _line_tax, 5)

                            lines[line_number] = line
                    if total_servicio_salon:
                        total_servicio_salon = round(total_servicio_salon, 5)
                        total_otros_cargos += total_servicio_salon
                        otros_cargos_id += 1
                        otros_cargos[otros_cargos_id] = {
                            'TipoDocumento': '06',
                            'Detalle': escape('Servicio salon 10%'),
                            'MontoCargo': total_servicio_salon
                        }

                    # TODO: CORREGIR BUG NUMERO DE FACTURA NO SE
                    # GUARDA EN LA REFERENCIA DE LA NC CUANDO SE CREA MANUALMENTE
                    if inv.invoice_id and not inv.invoice_origin:
                        inv.invoice_origin = inv.invoice_id.display_name

                    if cabys_error_msg:
                        inv._cr_einvoice_fail(cabys_error_msg)
                        continue

                    if _old_rate_exoneration:
                        inv._cr_einvoice_fail(_('Review definition of tax with exemption, '
                                                'is in base 100 and must be base 13.'))
                        continue

                    if abs(base_subtotal + total_impuestos +
                            total_otros_cargos - total_iva_devuelto - inv.amount_total) > 0.5:
                        inv._cr_einvoice_fail(
                            _('Invoice amount does not match amount for XML. '
                                    'Invoice: %s XML:%s base:%s VAT:%s otros_cargos:%s iva_devuelto:%s') % (
                                        inv.amount_total, (base_subtotal + total_impuestos +
                                                            total_otros_cargos - total_iva_devuelto),
                                        base_subtotal, total_impuestos, total_otros_cargos, total_iva_devuelto))
                        continue
                    total_servicio_gravado = round(total_servicio_gravado, 5)
                    total_servicio_exento = round(total_servicio_exento, 5)
                    total_servicio_exonerado = round(total_servicio_exonerado, 5)
                    total_mercaderia_gravado = round(total_mercaderia_gravado, 5)
                    total_mercaderia_exento = round(total_mercaderia_exento, 5)
                    total_mercaderia_exonerado = round(total_mercaderia_exonerado, 5)
                    total_otros_cargos = round(total_otros_cargos, 5)
                    total_iva_devuelto = round(total_iva_devuelto, 5)
                    base_subtotal = round(base_subtotal, 5)
                    total_impuestos = round(total_impuestos, 5)
                    total_descuento = round(total_descuento, 5)
                    xml_string_builder = api_facturae.gen_xml_v4_4(
                        inv, sale_conditions, total_servicio_gravado,
                        total_servicio_exento, total_servicio_exonerado,
                        total_mercaderia_gravado, total_mercaderia_exento,
                        total_mercaderia_exonerado, total_otros_cargos, total_iva_devuelto, base_subtotal,
                        total_impuestos, total_descuento, lines,
                        otros_cargos, currency_rate, invoice_comments,
                        tipo_documento_referencia, numero_documento_referencia,
                        fecha_emision_referencia, codigo_referencia, razon_referencia,
                        total_servicio_no_sujeto=round(total_servicio_no_sujeto, 5),
                        total_mercaderia_no_sujeto=round(total_mercaderia_no_sujeto, 5))

                    xml_to_sign = str(xml_string_builder)
                    xml_firmado = api_facturae.sign_xml(
                        inv.company_id.sudo().signature,
                        inv.company_id.sudo().frm_pin,
                        xml_to_sign)
                    
                    total_no_sujeto = round(total_servicio_no_sujeto + total_mercaderia_no_sujeto, 5)
                    rep_sale_condition = api_facturae.REP_SALE_CONDITIONS.get(sale_conditions)
                    if rep_sale_condition:
                        try:
                            rep_xml_builder = api_facturae.generate_rep_xml(inv, 'REP', rep_sale_condition, lines, currency_rate,
                                                                            total_servicio_gravado, total_mercaderia_gravado, 
                                                                            total_servicio_exento, total_mercaderia_exento,
                                                                            total_servicio_exonerado, total_mercaderia_exonerado, base_subtotal,
                                                                            total_impuestos, total_iva_devuelto,
                                                                            total_otros_cargos,
                                                                            total_no_sujeto=total_no_sujeto)
                            inv.sudo().rep_string = rep_xml_builder
                        except Exception as error:
                            inv.message_post(subject=_('Error'),
                                            body=_('Warning!.\n Error in generate_rep_xml: ') + str(error))
                            continue
                    
                    inv.fname_xml_comprobante = inv.tipo_documento + '_' + inv.number_electronic + '.xml'
                    self.env['ir.attachment'].sudo().create({'name': inv.fname_xml_comprobante,
                                                                'type': 'binary',
                                                                'datas': base64.b64encode(xml_firmado),
                                                                'res_model': self._name,
                                                                'res_id': inv.id,
                                                                'res_field': 'xml_comprobante',
                                                                'res_name': inv.fname_xml_comprobante,
                                                                'mimetype': 'text/xml'})

                    _logger.info('E-INV CR - SIGNED XML:%s', inv.fname_xml_comprobante)
                else:
                    xml_firmado = base64.b64decode(inv.xml_comprobante)

                # Get token from Hacienda
                token_m_h = api_facturae.get_token_hacienda(inv, inv.company_id.frm_ws_ambiente)

                response_json = api_facturae.send_xml_fe(inv, token_m_h, inv.date_issuance,
                                                            xml_firmado, inv.company_id.frm_ws_ambiente)

                response_status = response_json.get('status')
                response_text = response_json.get('text')

                if 200 <= response_status <= 299:
                    inv.write({'state_tributacion': 'procesando', 'einvoice_error_detail': False, 'error_count': 0,
                               'einvoice_check_count': 0})
                    inv.electronic_invoice_return_message = response_text
                else:
                    if response_text.find('ya fue recibido anteriormente') != -1:
                        inv.write({'state_tributacion': 'procesando', 'error_count': 0, 'einvoice_check_count': 0})
                        inv.message_post(subject=_('Error'),
                                            body=_('Already received previously, it is passed to consult'))
                    elif inv.error_count >= MAX_SEND_ATTEMPTS:
                        inv.electronic_invoice_return_message = response_text
                        inv._cr_einvoice_fail(response_text or _('Hacienda refused the document (HTTP %s).',
                                                                 response_status))
                        _logger.error('E-INV CR  - Invoice: %s Status: %s Error sending XML: %s',
                                      inv.number_electronic, response_status, response_text)
                    else:
                        inv.error_count += 1
                        inv.state_tributacion = 'ne'
                        inv.message_post(subject=_('Error'), body=response_text)
                        _logger.error('E-INV CR  - Invoice: %s  Status: %s Error sending XML: %s',
                                      inv.number_electronic, response_status, response_text)
            except api_facturae.HaciendaUnavailable as error:
                inv._cr_einvoice_hacienda_unavailable(error)
                continue
            except Exception as error:
                inv._cr_einvoice_fail(_('Warning!.\n Error in generate_and_send_invoice: ') + str(error))
                continue

    # ------------------------------------------------------------------ problems: detail, alerts, actions

    def write(self, vals):
        if vals.get('state') in ('draft', 'cancel'):
            self._cr_check_not_at_hacienda()
        previous = {move.id: move.state_tributacion for move in self} if 'state_tributacion' in vals else None
        result = super().write(vals)
        if previous is not None:
            self._cr_einvoice_state_changed(previous)
        return result

    def _cr_einvoice_alerts_apply(self):
        """Documents the company issues: invoices, tickets, notes and FEC (not received vendor bills)."""
        self.ensure_one()
        return self.move_type in ('out_invoice', 'out_refund') or self.tipo_documento == 'FEC'

    def _cr_check_not_at_hacienda(self):
        """A document Hacienda accepted, or is processing, still exists for them after being cancelled here: it is
        corrected with another document. One never sent, or rejected, can be cancelled."""
        for move in self:
            if move.state_tributacion not in EINVOICE_LIVE_STATES or not move._cr_einvoice_alerts_apply():
                continue
            if move.move_type not in ('out_invoice', 'out_refund'):
                raise UserError(_('%s is at Hacienda (accepted or being processed): it cannot be cancelled or set '
                                  'back to draft.', move.display_name))
            if move.move_type == 'out_refund':
                raise UserError(_('%s is at Hacienda (accepted or being processed): it cannot be cancelled or set '
                                  'back to draft. To correct it, issue a debit note.', move.display_name))
            raise UserError(_('%s is at Hacienda (accepted or being processed): it cannot be cancelled or set back '
                              'to draft. To correct it, issue a credit note.', move.display_name))

    def _cr_einvoice_tell_still_processing(self, detail):
        """Alert, once, a document Hacienda keeps processing. It stays as it is whatever happens to the alert."""
        self.ensure_one()
        self.einvoice_error_detail = detail
        if not self._cr_einvoice_alerts_apply():
            return
        try:
            with self.env.cr.savepoint():
                self._cr_einvoice_alert()
        except Exception:
            _logger.exception('E-INV CR - could not alert the company about %s', self.number_electronic)

    def _cr_einvoice_state_changed(self, previous):
        for move in self.filtered(lambda m: m._cr_einvoice_alerts_apply()):
            state = move.state_tributacion
            try:
                with self.env.cr.savepoint():
                    if state in EINVOICE_PROBLEM_STATES and previous.get(move.id) != state:
                        if previous.get(move.id) in EINVOICE_IN_PROCESS_STATES:
                            move.activity_feedback([EINVOICE_ISSUE_ACTIVITY])
                        move._cr_einvoice_alert()
                    elif state == 'aceptado':
                        move.activity_feedback([EINVOICE_ISSUE_ACTIVITY], feedback=_('Accepted by Hacienda.'))
            except Exception:
                # The document keeps its new state; only the alert is lost, and the log says so.
                _logger.exception('E-INV CR - could not alert the company about %s', move.number_electronic)
            taken = state in EINVOICE_IN_PROCESS_STATES and previous.get(move.id) not in EINVOICE_IN_PROCESS_STATES
            if (state == 'aceptado' or taken) and move.einvoice_error_detail:
                move.einvoice_error_detail = False

    def _cr_einvoice_fail(self, detail, state='error'):
        """Leave the document in a state that needs someone (the company is alerted), saying why."""
        for move in self:
            move.write({'einvoice_error_detail': detail, 'state_tributacion': state})
            move.message_post(subject=_('Error'), body=detail)

    def _cr_einvoice_hacienda_unavailable(self, error):
        """Hacienda could not be reached: back to the send queue, unless it has failed too many times."""
        self.ensure_one()
        self.error_count += 1
        if self.tipo_documento == 'FEC':
            self._cr_einvoice_fail(_('Hacienda did not answer (%s). Press "Send FEC" again later.', error))
        elif self.error_count >= MAX_SEND_ATTEMPTS:
            self._cr_einvoice_fail(_('Hacienda did not answer after %(count)s attempts: %(error)s',
                                     count=self.error_count, error=error))
        else:
            self.write({'state_tributacion': False, 'einvoice_error_detail': _(
                'Hacienda did not answer (%s). The document is sent again automatically.', error)})
            _logger.warning('E-INV CR - %s back to the send queue: %s', self.number_electronic, error)

    def _cr_einvoice_alert_lang(self):
        company = self.company_id
        return company.einvoice_issue_user_id.lang or company.partner_id.lang or self.env.lang

    def _cr_einvoice_alert_texts(self):
        """Texts of the problem alert, in the language of this recordset's context."""
        self.ensure_one()
        number = self.number_electronic or self.name
        if self.state_tributacion == 'rechazado':
            subject = _('URGENT: Hacienda rejected the electronic document %s', number)
            todo = _('Fix the data and press "Issue Replacement" on the document: it gets a new number and '
                     'refers to the rejected one.')
        elif self.state_tributacion in EINVOICE_IN_PROCESS_STATES:
            subject = _('Hacienda is still processing the electronic document %s', number)
            todo = ''
        else:
            subject = _('URGENT: the electronic document %s could not be sent to Hacienda', number)
            todo = _('Fix the cause and press "Retry Sending" on the document.')
        if self.state_tributacion in EINVOICE_IN_PROCESS_STATES:
            todo = _('Nothing to fix here: it keeps being checked. If it does not change, ask Hacienda.')
        elif self.tipo_documento == 'FEC':
            todo = _('Fix the cause and press "Send FEC" on the document.')
        elif not self.state_tributacion:
            todo = _('Fix the cause: the document stays in the queue and is sent automatically.')
        return {
            'subject': subject,
            'todo': todo,
            'detail': self.einvoice_error_detail or self.electronic_invoice_return_message or
            _('See the messages of the document.'),
            'detail_label': _('Detail:'),
            'customer': _('Customer: %(customer)s. Amount: %(amount)s.',
                          customer=self.partner_id.display_name or '-',
                          amount=self._cr_einvoice_alert_amount()),
            'open': _('Open the document'),
        }

    def _cr_einvoice_alert_amount(self):
        """The total as a person reads it: two decimals, whatever the precision the currency is kept with."""
        currency = self.currency_id
        parts = [currency.symbol or currency.name, formatLang(self.env, self.amount_total, digits=2)]
        return '\xa0'.join(parts if currency.position == 'before' else parts[::-1])

    def _cr_einvoice_alert(self):
        """Tell the company a document needs attention: an activity for the responsible user (one at a
        time per document) and an urgent e-mail to the company's address for these problems."""
        self.ensure_one()
        company = self.company_id
        # The alert goes out in the language of whoever handles these problems.
        text = self.with_context(lang=self._cr_einvoice_alert_lang())._cr_einvoice_alert_texts()
        user = company.einvoice_issue_user_id
        activity_type = self.env.ref(EINVOICE_ISSUE_ACTIVITY, raise_if_not_found=False)
        if user and activity_type and not self.activity_ids.filtered(lambda a: a.activity_type_id == activity_type):
            self.activity_schedule(EINVOICE_ISSUE_ACTIVITY, summary=text['subject'],
                                   note=Markup('<p>%s</p><p>%s</p>') % (text['detail'], text['todo']),
                                   user_id=user.id)
        if company.einvoice_issue_email:
            url = '%s/odoo/account.move/%s' % (self.get_base_url(), self.id)
            body = Markup('<p>%s</p><p><b>%s</b> %s</p><p>%s</p><p><a href="%s">%s</a></p>') % (
                text['customer'], text['detail_label'], text['detail'], text['todo'], url, text['open'])
            self.env['mail.mail'].sudo().create({
                'subject': text['subject'],
                'body_html': body,
                'email_to': company.einvoice_issue_email,
                'email_from': company.email_formatted or self.env.user.email_formatted,
                'model': self._name,
                'res_id': self.id,
                'auto_delete': True,
            })
            self.env.ref('mail.ir_cron_mail_scheduler_action')._trigger()

    def _cr_einvoice_archive_xmls(self, note):
        """Keep the document's XMLs in its chatter and clear them, so a new XML can be built."""
        self.ensure_one()
        attachments = []
        for field, fname in (('xml_comprobante', 'fname_xml_comprobante'),
                             ('xml_respuesta_tributacion', 'fname_xml_respuesta_tributacion')):
            if self[field]:
                attachments.append((self[fname] or field + '.xml', base64.b64decode(self[field])))
        self.message_post(body=note, attachments=attachments)
        self.write({'xml_comprobante': False, 'fname_xml_comprobante': False,
                    'xml_respuesta_tributacion': False, 'fname_xml_respuesta_tributacion': False})

    def action_cr_einvoice_retry(self):
        """Retry Sending, for a document in 'error' once its cause is fixed."""
        api_facturae.check_einvoice_sender(self.env)
        for inv in self.filtered(lambda m: m.state_tributacion == 'error'):
            if inv.xml_comprobante and inv.number_electronic:
                # Raises (and tells the user) when Hacienda cannot be reached: nothing changes then.
                token = api_facturae.get_token_hacienda(inv, inv.company_id.frm_ws_ambiente)
                answer = api_facturae.consulta_clave(inv.number_electronic, token, inv.company_id.frm_ws_ambiente)
                if answer.get('status') == 200:
                    # Hacienda already has it: take its answer instead of sending it again.
                    inv.write({'state_tributacion': 'procesando', 'error_count': 0, 'einvoice_check_count': 0,
                               'einvoice_error_detail': False})
                    inv.message_post(body=_('Hacienda already has this document: its answer is checked '
                                            'automatically in a few minutes.'))
                    continue
                if answer.get('status') != 400:
                    raise UserError(_('Hacienda could not be queried right now. Try again in a few minutes.'))
                # Never received: build the XML again from the current data, with the same key.
                inv._cr_einvoice_archive_xmls(_('Sending again. The XML Hacienda did not receive:'))
            inv.write({'state_tributacion': False, 'error_count': 0, 'einvoice_check_count': 0,
                       'einvoice_error_detail': False})
            inv.generate_and_send_invoice()

    def _cr_einvoice_issue_date(self):
        """Date the document was issued to Hacienda: from date_issuance, else from its key (ddmmyy)."""
        self.ensure_one()
        if self.date_issuance:
            try:
                return fields.Date.to_date(self.date_issuance[:10])
            except ValueError:
                pass
        key = self.number_electronic or ''
        if len(key) == 50 and key[3:9].isdigit():
            return datetime.date(2000 + int(key[7:9]), int(key[5:7]), int(key[3:5]))
        return self.invoice_date or fields.Date.context_today(self)

    def action_cr_einvoice_replace(self):
        """Issue Replacement, for a document Hacienda rejected: the same document gets a new consecutive and
        key, refers to the rejected key with code 16 ("Sustituye comprobante electrónico rechazado") and is
        sent again. The rejected XMLs stay in the chatter."""
        api_facturae.check_einvoice_sender(self.env)
        reference_code = self.env.ref('cr_electronic_invoice.ReferenceCode_16')
        for inv in self.filtered(lambda m: m.state_tributacion == 'rechazado'
                                 and m.move_type in ('out_invoice', 'out_refund')):
            old_key = inv.number_electronic
            old_date = inv._cr_einvoice_issue_date()
            tipo_documento, sequence = inv.get_invoice_sequence()
            if not sequence:
                raise UserError(_('The journal has no electronic sequence for %s.', tipo_documento))
            key = api_facturae.get_clave_hacienda(inv, tipo_documento, sequence,
                                                  inv.journal_id.sucursal or inv.company_id.sucursal_MR,
                                                  inv.journal_id.terminal or inv.company_id.terminal_MR,
                                                  inv._cr_einvoice_situation())
            inv._cr_einvoice_archive_xmls(_('Replaced: Hacienda rejected the document %s. Its XMLs:', old_key))
            vals = {'tipo_documento': tipo_documento, 'number_electronic': key.get('clave'),
                    'sequence': key.get('consecutivo'), 'name': key.get('consecutivo'),
                    'state_tributacion': False, 'error_count': 0, 'einvoice_check_count': 0,
                    'einvoice_error_detail': False,
                    'state_email': False, 'electronic_invoice_return_message': False}
            reference_document = self.env['reference.document'].search(
                [('code', '=', REJECTED_DOCUMENT_REFERENCE)], limit=1)
            # A credit or debit note keeps its reference to the document it corrects; anything that already
            # refers to another document keeps that reference too.
            if not inv.invoice_id and reference_document and \
                    (not inv.reference_code_id or inv.reference_code_id == reference_code):
                vals.update(reference_code_id=reference_code.id, reference_document_id=reference_document.id,
                            not_loaded_invoice=old_key, not_loaded_invoice_date=old_date)
            inv.write(vals)
            inv.generate_and_send_invoice()

    def _cr_reversal_reference_vals(self, reference_code):
        """Values that make a note refer to this document (the invoice or ticket it reverses), with
        `reference_code`: what Hacienda reads in InformacionReferencia. For paths that reverse without the
        reversal wizard, such as a Point of Sale refund."""
        self.ensure_one()
        code = REFERENCE_DOCUMENT_CODES.get(self.tipo_documento)
        if not code:
            # cr_electronic_invoice_pos posts with _post, without action_post's «Incomplete reference data» check.
            _logger.warning("%s (voucher type %s) has no Hacienda reference document type: the note that reverses "
                            "it has no referenced document type and Hacienda will reject it", self.display_name,
                            self.tipo_documento)
        document = self.env['reference.document'].search([('code', '=', code)], limit=1) if code else \
            self.env['reference.document']
        return {'invoice_id': self.id, 'reference_code_id': reference_code.id,
                'reference_document_id': document.id}

    def _cr_refer_to_reversed_entry(self):
        """A customer credit note posted with action_post but made outside the reversal wizard (created from the
        backend, an import or another module) only knows the document it reverses (reversed_entry_id): it refers
        to it, with what Hacienda reads in InformacionReferencia and nobody else set. It does not cover the Point of
        Sale of cr_electronic_invoice_pos, which posts its invoices with _post and sets the reference when it
        creates the note (pos.order._cr_refund_reference); cr_pos_einvoice posts them with action_post. The referenced
        document type follows the reversed document (FE 01, TE 04...); the reference code is 01 «Anula
        Documento de Referencia» when the note reverses its whole amount, else 02 «Corrige monto». Whatever the
        wizard, the user or another module already set is kept."""
        for move in self.filtered(lambda m: m.move_type == 'out_refund' and m.reversed_entry_id):
            if not move.invoice_id:
                move.invoice_id = move.reversed_entry_id
            reversed_move = move.reversed_entry_id
            if move.invoice_id != reversed_move:
                continue
            if not move.reference_document_id:
                move.reference_document_id = self.env['reference.document'].search(
                    [('code', '=', REFERENCE_DOCUMENT_CODES.get(reversed_move.tipo_documento))], limit=1)
            if not move.reference_code_id:
                whole = move.currency_id == reversed_move.currency_id and not move.currency_id.compare_amounts(
                    move.amount_total, reversed_move.amount_total)
                move.reference_code_id = self.env.ref(
                    'cr_electronic_invoice.ReferenceCode_1' if whole else 'cr_electronic_invoice.ReferenceCode_2')

    def get_invoice_sequence(self):
        tipo_documento = self.tipo_documento
        sequence = False

        if self.move_type == 'out_invoice':
            # tipo de identificación
            if self.partner_id and self.partner_id.vat and not self.partner_id.identification_id:
                raise UserError(_('Select the type of client identification in your profile'))

            if self.tipo_documento == 'FE' and \
               (not self.partner_id.vat or self.partner_id.identification_id.code == '05'):
                self.tipo_documento = 'TE'
            if self.tipo_documento == 'FE':
                sequence = self.journal_id.FE_sequence_id.next_by_id()
            elif self.tipo_documento == 'TE':
                sequence = self.journal_id.TE_sequence_id.next_by_id()
            elif self.tipo_documento == 'FEE':
                sequence = self.journal_id.FEE_sequence_id.next_by_id()
            elif self.tipo_documento == 'ND':
                sequence = self.journal_id.ND_sequence_id.next_by_id()
            tipo_documento = self.tipo_documento

        # Credit Note
        elif self.move_type == 'out_refund':
            tipo_documento = 'NC'
            sequence = self.journal_id.NC_sequence_id.next_by_id()

        # Digital Supplier Invoice
        elif self.move_type == 'in_invoice' and self.partner_id.country_id and \
            self.partner_id.country_id.code == 'CR' and self.partner_id.identification_id and \
                self.partner_id.vat and self.xml_supplier_approval is False and self.tipo_documento != 'CONT':
            tipo_documento = 'FEC'
            sequence = self.company_id.FEC_sequence_id.next_by_id()
            
        elif self.move_type == 'in_invoice' and self.partner_id.country_id and \
            self.partner_id.country_id.code != 'CR' and self.partner_id.identification_id and \
                self.partner_id.vat and self.xml_supplier_approval is False and self.tipo_documento != 'CONT':
            tipo_documento = 'FEC'
            sequence = self.company_id.FEC_sequence_id.next_by_id()

        return (tipo_documento, sequence)

    def action_post(self):
        # an activity configured after the draft was made
        self.filtered(lambda m: m.is_invoice() and not m.economic_activity_id)._compute_economic_activity_id()
        # 19-port: the form's Confirm button enables Odoo 19's abnormal invoice detection.
        # When an amount or date looks unusual, core posts nothing and returns its
        # "Confirm Entries" dialog (validate.account.move). That return value used to be
        # discarded below, so the user saw nothing and the invoice stayed in draft. Hand
        # the dialog back untouched; its Confirm comes back through action_post with
        # detection disabled (wizard/validate_account_move.py), so the Hacienda steps
        # below still run.
        if (
            not self.env.context.get('disable_abnormal_invoice_detection', True)
            and self.filtered(lambda m: m.abnormal_amount_warning or m.abnormal_date_warning)
        ):
            return super().action_post()

        result = False
        # Revisamos si el ambiente para Hacienda está habilitado
        for inv in self:
            if inv.company_id.frm_ws_ambiente == 'disabled':
                result = super(AccountInvoiceElectronic, inv).action_post() or result
                inv.tipo_documento = 'disabled'
                continue

            if inv.state_tributacion in ['aceptado', 'rechazado', 'procesando'] or inv.move_type in ('entry'):
                if inv.state == 'draft':
                    result = super(AccountInvoiceElectronic, inv).action_post() or result
                    continue
            
            if inv.show_exoneration:
                partner = inv.partner_id
                missing = inv._cr_exoneration_missing_fields()
                if missing:
                    raise UserError(
                        _('With fiscal position "%s" the following customer fields are required: %s')
                        % (EXONERATION_FISCAL_POSITION, ", ".join(missing))
                    )
                if partner.date_expiration and partner.date_expiration < datetime.date.today():
                    raise UserError(_("The exoneration of this client has expired"))
                problems = inv._cr_exoneration_problems()
                if problems:
                    raise UserError("\n".join(problems))
            elif inv.partner_id.has_exoneration and inv.partner_id.date_expiration and \
                    (inv.partner_id.date_expiration < datetime.date.today()):
                raise UserError(_('The exoneration of this client has expired'))

            currency = inv.currency_id
            sequence = False
            inv._cr_refer_to_reversed_entry()
            inv._check_reference_other()
            if (inv.invoice_id) and not (inv.reference_code_id and inv.reference_document_id):
                raise UserError(_('Incomplete reference data for credit note'))
            elif (inv.not_loaded_invoice or inv.not_loaded_invoice_date) and not \
                (inv.not_loaded_invoice and inv.not_loaded_invoice_date and
                 inv.reference_code_id and inv.reference_document_id):
                raise UserError(_('Incomplete reference data for credit note not uploaded'))

            if inv.move_type == 'in_invoice' and inv.partner_id.country_id and \
                inv.partner_id.country_id.code == 'CR' and inv.partner_id.identification_id and \
                    inv.partner_id.vat and inv.economic_activity_id is False:
                raise UserError(_('FEC invoices require that the supplier has defined the economic activity'))
            # tipo de identificación
            if not inv.company_id.identification_id:
                raise UserError(_('Select the type of issuer identification in the company profile'))

            if inv.partner_id and inv.partner_id.vat:
                id_code = inv.partner_id.identification_id and inv.partner_id.identification_id.code
                identificacion = clean_identification(inv.partner_id.vat, id_code)
                if not id_code:
                    if len(identificacion) == 9:
                        id_code = '01'
                    elif len(identificacion) == 10:
                        id_code = '02'
                    elif len(identificacion) in (11, 12):
                        id_code = '03'
                    else:
                        id_code = '05'

                if id_code == '01' and len(identificacion) != 9:
                    raise UserError(_("The recipient's Physical ID must have 9 digits"))
                elif id_code == LEGAL_ID_CODE and not is_legal_id(identificacion):
                    raise UserError(_('The Legal ID of the recipient must have 10 characters: 4 digits '
                                      'and a consecutive of 6 digits or letters'))
                elif id_code == '03' and len(identificacion) not in (11, 12):
                    raise UserError(_("The recipient's DIMEX identification must have 11 or 12 digits"))
                elif id_code == '04' and len(identificacion) != 10:
                    raise UserError(_('The NITE identification of the receiver must have 10 digits'))

            if inv.invoice_payment_term_id and not inv.invoice_payment_term_id.sale_conditions_id:
                raise UserError(_('The electronic invoice could not be created: \n'
                                'You must set up payment terms for %s') % (inv.invoice_payment_term_id.name))

            # Validate if invoice currency is the same as the company currency
            if currency.name != inv.company_id.currency_id.name and (not currency.rate_ids or not
                                                                     (len(currency.rate_ids) > 0)):
                raise UserError(_('There is no registered exchange rate for the currency %s') % currency.name)

            # Digital Invoice or ticket
            if inv.move_type in ('out_invoice', 'out_refund') and inv.number_electronic:
                pass
            else:
                (tipo_documento, sequence) = inv.get_invoice_sequence()
                if tipo_documento and sequence:
                    inv.tipo_documento = tipo_documento
                else:
                    if inv.state == 'draft':
                        result = super(AccountInvoiceElectronic, inv).action_post() or result
                        continue

            inv._update_iva_devuelto_line()
            if inv.state == 'draft':
                result = super(AccountInvoiceElectronic, inv).action_post() or result
            if not inv.number_electronic:
                # if journal doesn't have sucursal use default from company
                sucursal_id = inv.journal_id.sucursal or inv.company_id.sucursal_MR

                # if journal doesn't have terminal use default from company
                terminal_id = inv.journal_id.terminal or inv.company_id.terminal_MR

                response_json = api_facturae.get_clave_hacienda(inv,
                                                                inv.tipo_documento,
                                                                sequence,
                                                                sucursal_id,
                                                                terminal_id,
                                                                inv._cr_einvoice_situation())
                if response_json:
                    inv.number_electronic = response_json.get('clave')
                    inv.sequence = response_json.get('consecutivo')

            if inv.sequence:
                inv.name = inv.sequence
            inv.state_tributacion = False
        # e.g. core's "auto-post similar bills?" suggestion, shown after posting
        return result

    def _cr_payment_method_totals(self, total, vat_given_back=0.0):
        """The means of payment of the document as (code, amount) pairs, adding up to its total. The amount is
        only reported when there is more than one: a single one goes without it."""
        self.ensure_one()
        return [(str(self.payment_methods_id.sequence), None)]

    def _cr_einvoice_situation(self):
        """Situation of the document for its electronic number (a key of SituacionComprobante)."""
        self.ensure_one()
        return 'sininternet' if self.cr_offline_sale_datetime else 'normal'

    def _cr_corrects_a_ticket(self):
        """Whether this note corrects a ticket through other notes: a debit note that cancels the credit note of a
        ticket refers to the credit note, and has no receiver either."""
        self.ensure_one()
        note, seen = self, set()
        while note.tipo_documento in ('NC', 'ND') and note.id not in seen:
            seen.add(note.id)
            if note.reference_document_id.code == REFERENCE_DOCUMENT_CODES['TE']:
                return True
            note = note.invoice_id
            if note.tipo_documento == 'TE':
                return True
        return False

    def _cr_einvoice_negative_lines(self, skip_downpayments=False):
        """Hacienda takes no negative line. A negative one (a promotion, a loyalty reward, a global discount) is
        sent as a discount of the positive lines with the same taxes, shared by their amounts, so the total and the
        VAT of the document are those of the invoice, and the accounting entry does not change. Its code is the one
        of the negative line, or the commercial one (07) when it has none.

        Returns ({positive line id: discount without taxes}, ids of the negative lines, error message or False).
        What is not a discount (a gift card or eWallet payment, a down payment, a returned product) or does not fit
        in the lines with its taxes is an error: it is never left out or moved to another tax."""
        self.ensure_one()
        currency = self.currency_id
        refunded_product = self._iva_devuelto_product()
        payment_products = self._cr_einvoice_payment_products()
        positive, negative, names, negative_ids = defaultdict(list), defaultdict(float), defaultdict(list), set()
        units, codes = defaultdict(float), defaultdict(set)
        for line in self.invoice_line_ids:
            product = line.product_id
            if line.display_type != 'product' or not line._cr_einvoice_has_amount() or (
                    product and (product == refunded_product or product.categ_id.name == 'Otros Cargos')):
                continue
            if skip_downpayments and line._cr_is_downpayment_deduction():
                continue
            price = line.tax_ids.compute_all(
                line.price_unit, currency, 1, product=product, partner=self.partner_id)['total_excluded']
            price = round(price, 5)
            # rounded as the XML does it, so a line covered in full is left at exactly zero
            line_discount = round(price * line.quantity * line.discount / 100.0, 5)
            amount = round(round(price * line.quantity, 5) - line_discount, 5)
            taxes = tuple(sorted(line.tax_ids.ids))
            units[taxes] += abs(line.quantity)
            # by the sign of the price too: a negative line with a 100 % discount adds up to -0.0
            if price >= 0 and amount >= 0 and line.quantity > 0:
                positive[taxes].append((line.id, amount))
                continue
            if product and product in payment_products:
                return {}, set(), self.env._(
                    'The line "%s" pays with a gift card or eWallet: it is not a discount, and sending it in the '
                    'electronic document is not supported.', line.name)
            if line.is_downpayment:
                return {}, set(), self.env._(
                    'The line "%s" deducts a down payment: it is not a discount, and sending it in the electronic '
                    'document is not supported.', line.name)
            if line.quantity < 0:
                return {}, set(), self.env._(
                    'The line "%s" has a negative quantity: a return needs its own credit note.', line.name)
            code = line.discount_code_id.code or DEFAULT_DISCOUNT_CODE
            other = (line.other_discount_code or '').strip() if code == '99' else ''
            if code == '99' and not other:
                return {}, set(), self.env._(
                    'The line "%s" has the discount code 99: write what the discount is.', line.name)
            codes[taxes].add((DEFAULT_DISCOUNT_CODE if code in CODES_NOT_FOR_NEGATIVE_LINES else code, other))
            if len(codes[taxes]) > MAX_SHARED_DISCOUNTS:
                return {}, set(), self.env._(
                    'The line "%s" brings one discount code too many: a line of the electronic document takes 5 '
                    'discounts at most.', line.name)
            negative[taxes] -= amount
            names[taxes].append(line.name or '')
            negative_ids.add(line.id)

        discounts = {}
        for taxes, amount in negative.items():
            targets = [(line_id, value) for line_id, value in positive.get(taxes, []) if value > 0]
            available = sum(value for _line_id, value in targets)
            # The price without taxes is rounded per unit (at most half a rounding each, in the currency of the
            # invoice), so a 100 % promotion may exceed the other lines by that much
            tolerance = currency.rounding * (units[taxes] / 2 + 1)
            if amount - available > tolerance:
                return {}, set(), self.env._(
                    'The discount "%(name)s" cannot be sent: %(amount)s without taxes, but the lines with the same '
                    'taxes only add up to %(available)s.', name=', '.join(names[taxes]),
                    amount=round(amount, 2), available=round(available, 2))
            if not amount:
                continue
            if available - amount <= max(0.0001, 0.00001 * (units[taxes] + 1)):
                # a 100 % promotion: nothing is left of the lines, not even 0.00001 (written as "1e-05")
                discounts.update(targets)
                continue
            total = amount
            left = total
            for position, (line_id, value) in enumerate(targets, 1):
                share = left if position == len(targets) else total * value / available
                share = min(round(share, 5), value)
                discounts[line_id] = share
                left -= share
        return discounts, negative_ids, False

    def _cr_einvoice_shared_by_code(self, shared, negative_ids):
        """Split the discount each positive line takes among the codes of the negative lines with its taxes, in the
        proportion of their amounts: {positive line id: [(code, nature, other code, amount)]}."""
        self.ensure_one()
        amounts = defaultdict(dict)
        for line in self.invoice_line_ids.filtered(lambda ln: ln.id in negative_ids):
            code, nature, other = line.discount_code_id.code, line.discount_code_id.name, False
            if not code or code in CODES_NOT_FOR_NEGATIVE_LINES:
                code, nature = DEFAULT_DISCOUNT_CODE, DEFAULT_DISCOUNT_NATURE
            elif code == '99':
                text = line.other_discount_code.strip()
                nature, other = text[:80], escape(text[:100])
            key = (code, escape(nature or DEFAULT_DISCOUNT_NATURE), other)
            taxes = tuple(sorted(line.tax_ids.ids))
            amounts[taxes][key] = amounts[taxes].get(key, 0.0) + abs(line.price_subtotal)
        result = {}
        for line in self.invoice_line_ids.filtered(lambda ln: shared.get(ln.id)):
            codes = amounts.get(tuple(sorted(line.tax_ids.ids))) or {
                (DEFAULT_DISCOUNT_CODE, DEFAULT_DISCOUNT_NATURE, False): 1.0}
            total, left, parts = sum(codes.values()), shared[line.id], []
            for position, (key, amount) in enumerate(codes.items(), 1):
                part = left if position == len(codes) else round(shared[line.id] * amount / total, 5) if total else 0.0
                left = round(left - part, 5)
                if part:
                    parts.append((*key, part))
            result[line.id] = parts
        return result

    def _cr_einvoice_payment_products(self):
        """Products of the lines that pay with a gift card or an eWallet (when loyalty is installed)."""
        if 'loyalty.reward' not in self.env:
            return self.env['product.product']
        return self.env['loyalty.reward'].sudo().with_context(active_test=False).search(
            [('program_id.program_type', 'in', ('gift_card', 'ewallet'))]).discount_line_product_id

    def _iva_devuelto_product(self):
        # The xmlid is the product.template; invoice lines hold its product.product.
        return self.env.ref('cr_electronic_invoice.product_iva_devuelto').product_variant_id

    def _update_iva_devuelto_line(self):
        """Paid by card ("Tarjeta"): one "IVA Devuelto" line refunding the VAT of the
        products flagged iva_devuelto_tarjeta, replacing any previous one.

        Hacienda caps the refund at the VAT of the health-service lines taxed at 4%
        ("Tarifa reducida 4%", code 04), so a flagged line with any other rate is left out
        rather than refunded and rejected."""
        self.ensure_one()
        if self.payment_methods_id.sequence != '02':
            return
        product = self._iva_devuelto_product()
        self.invoice_line_ids.filtered(lambda line: line.product_id == product).unlink()
        refundable = self.invoice_line_ids.filtered(
            lambda line: line.product_id.iva_devuelto_tarjeta
            and line.tax_ids and set(line.tax_ids.mapped('iva_tax_code')) == {'04'})
        # account.move.line has no price_tax in Odoo 19: the tax is total - subtotal.
        discounts, negative_ids, _error = self._cr_einvoice_negative_lines()
        iva_devuelto = 0.0
        # a negative line is already counted: it is what lowers the lines it discounts
        for line in refundable.filtered(lambda ln: ln.id not in negative_ids):
            vat = line.price_total - line.price_subtotal
            discount = discounts.get(line.id)
            if discount and line.price_subtotal:
                # a promotion lowers the VAT charged on the line, and so what is given back
                vat *= max(1 - discount / line.price_subtotal, 0)
            iva_devuelto += vat
        if not self.currency_id.is_zero(iva_devuelto):
            vals = {
                'move_id': self.id,
                'name': 'IVA Devuelto',
                'product_id': product.id,
                'price_unit': -iva_devuelto,
                'quantity': 1,
                # it gives VAT back: it must not be taxed by the account's or the company's default tax
                'tax_ids': [Command.clear()],
            }
            if product.property_account_income_id:
                vals['account_id'] = product.property_account_income_id.id
            self.env['account.move.line'].create(vals)

    @api.depends('move_type', 'tipo_documento', 'xml_supplier_approval')
    def _compute_issues_reference_info(self):
        """Whether we issue this document with <InformacionReferencia>.

        A vendor bill with the vendor's XML is only accepted or rejected (CCE, CPCE, RCE:
        just the receiver's message goes to Hacienda), and users often leave "Otros" as its
        reference code. Without that XML we issue a Factura Electrónica de Compra. Note that
        tipo_documento alone cannot tell: the partner onchange sets FE/TE on vendor bills
        too, and CCE is only assigned once the receiver's message is sent."""
        for move in self:
            if move.tipo_documento in ('CCE', 'CPCE', 'RCE', 'CONT', 'disabled'):
                move.issues_reference_info = False
            elif move.move_type in ('in_invoice', 'in_refund'):
                move.issues_reference_info = not move.xml_supplier_approval
            else:
                move.issues_reference_info = move.move_type in ('out_invoice', 'out_refund')

    def _check_reference_other(self):
        """Code 99 "Otros" must be described in 5 to 100 characters, or Hacienda rejects it.
        Only on the documents we issue with <InformacionReferencia>."""
        self.ensure_one()
        if not self.issues_reference_info:
            return
        for code, text, label in (
            (self.reference_code_code, self.reference_code_other, _("Other reference code")),
            (self.reference_document_code, self.reference_document_other, _("Other reference document type")),
        ):
            if code == '99' and not 5 <= len((text or '').strip()) <= 100:
                raise UserError(_('Reference code 99 "Otros" requires "%s" (5 to 100 characters).', label))

    @api.onchange('amount_total')
    def update_text_amount(self):
        for inv in self:
            inv.invoice_amount_text = extensions.text_converter.number_to_text_es(inv.amount_total)

    def get_amount_total_words(self, amount, export=False):
        amount_int = ("%.2f" %amount).split(".", 1)[0]
        amount_cents = ("%.2f" %amount).split(".", 1)[1]
        amount_int = int(amount_int)
        if export:
            return num2words(amount_int, lang='en').title() + (" and %s/100 %s" % (amount_cents, self.currency_id.currency_unit_label))
        else:
            if self.currency_id.currency_unit_label == 'Dollars':
                currency_unit_label = 'Dólares'
            else:
                currency_unit_label = 'Colones'
            return num2words(amount_int, lang='es').title() + (" y %s/100 %s" % (amount_cents, currency_unit_label))

    def _reverse_move_vals(self, default_values, cancel=True):
        move_vals = super()._reverse_move_vals(default_values, cancel)
        type_override = move_vals.get('type_override')
        if type_override:
            move_vals['move_type'] = type_override
            move_vals.pop('type_override')
        return move_vals

    @api.model_create_multi
    def create(self, vals_list):
        self._cr_copy_exchange_rate_on_total_reversal(vals_list)
        moves = super().create(vals_list)
        # the receipt text is signed with the company's key: a user's default value must not fill it
        moves.sudo().filtered('rep_string').rep_string = False
        return moves

    def _cr_copy_exchange_rate_on_total_reversal(self, vals_list):
        """A credit note that totally annuls its reversed document ("01 Anula Documento de Referencia",
        ReferenceCode_1 -- see _cr_refer_to_reversed_entry) must report Hacienda the same exchange rate
        the original document already has: a different one, even a rounding slip on an otherwise-correct
        rate, makes Hacienda reject it with error -511 "El tipo de cambio es diferente al indicado en el
        documento de referencia". Copy invoice_currency_rate from the reversed entry straight into the
        note's own creation values, so it is never written to an already-created move: invoice_currency_rate
        is a precompute=True stored compute field, so a value present here is kept as-is and skips its
        compute, which is what lets this work -- a write() on that field once the note already exists (e.g.
        from action_post, after _cr_refer_to_reversed_entry sets reference_code_id) can unbalance the entry
        on Odoo 19 when the note has tax lines (see T004279; not fixed here, that is core's bug), so the
        copy must happen here and nowhere later.

        A note made through the reversal wizard with "Código Referencia" already chosen carries
        reference_code_id in these same vals (account.move._reverse_moves + AccountMoveReversal.
        _prepare_default_reversal), so whether it is a whole annulment is already known. "Código
        Referencia" is only required by the view for out_refund/in_refund, though (see
        account_move_reversal_views.xml): a user reversing an out_invoice can leave it empty, and
        AccountMoveReversal._prepare_default_reversal sets invoice_currency_rate itself in that case,
        straight in these same vals -- not here, and unconditionally (no heuristic needed: that wizard
        never lets the user shrink the amount before the note is created, so every note it builds for
        an out_invoice is, at creation time, a full copy of the invoice). See that method's own
        docstring for why: core's reverse_moves() -> copy() sends the lines in `line_ids`, not
        `invoice_line_ids`, so _cr_is_whole_reversal_vals below -- which only reads invoice_line_ids --
        cannot preview that path either.

        A note made outside the wizard (backend, an import, another module) only carries
        reversed_entry_id: _cr_refer_to_reversed_entry decides "01" vs "02 Corrige monto" later, at
        action_post, by comparing amount_total with the reversed entry once the note already exists --
        too late to copy the rate safely (and self.new(vals) does not help here: unlike a real record,
        it never runs the dynamic-lines sync that builds line_ids, so its amount_total reads back as 0
        regardless of invoice_line_ids). _cr_is_whole_reversal_vals previews the SAME comparison straight
        from these creation values with account.tax.compute_all -- the same legacy, still-accurate tax
        API _cr_einvoice_negative_lines already relies on elsewhere in this file to total what is
        actually reported to Hacienda -- instead of a real amount_total. It only answers when the vals
        are a plain, ordinary line (no out-of-the-ordinary many2one/many2many command on tax_ids):
        anything it does not recognize is answered as "not a whole reversal", the same, conservative
        outcome as before this fix, rather than risk forcing the wrong rate from a guess.

        A partial reversal ("02 Corrige monto") is left untouched either way: only a whole annulment is
        covered. reversed_entry_id may be a dangling id (a stale value, a bad import): browse() alone would
        raise and take down the whole batch's create(), so its existence is checked first."""
        reference_code_1 = self.env.ref('cr_electronic_invoice.ReferenceCode_1', raise_if_not_found=False)
        if not reference_code_1:
            return
        for vals in vals_list:
            if vals.get('move_type') != 'out_refund' or 'invoice_currency_rate' in vals:
                continue
            reversed_entry_id = vals.get('reversed_entry_id')
            if not reversed_entry_id:
                continue
            reversed_entry = self.env['account.move'].browse(reversed_entry_id).exists()
            if not reversed_entry or not reversed_entry.invoice_currency_rate:
                continue
            reference_code_id = vals.get('reference_code_id')
            whole = reference_code_id == reference_code_1.id if reference_code_id else \
                self._cr_is_whole_reversal_vals(vals, reversed_entry)
            if whole:
                vals['invoice_currency_rate'] = reversed_entry.invoice_currency_rate

    def _cr_is_whole_reversal_vals(self, vals, reversed_entry):
        """Whether out_refund creation values vals would reverse the whole amount_total of reversed_entry,
        approximating the comparison _cr_refer_to_reversed_entry makes once the note already exists (same
        currency, same amount_total), straight from the creation values themselves (see
        _cr_copy_exchange_rate_on_total_reversal's docstring for why). Returns False -- "not a whole
        reversal", the answer that leaves the rate untouched -- for anything not shaped like a plain,
        ordinary credit note line: this is a best-effort preview, not a replacement for the real
        computation _cr_refer_to_reversed_entry does later."""
        if vals.get('currency_id') != reversed_entry.currency_id.id:
            return False
        currency = reversed_entry.currency_id
        partner = self.env['res.partner'].browse(vals.get('partner_id'))
        total = 0.0
        for command in vals.get('invoice_line_ids') or []:
            if not isinstance(command, (list, tuple)) or command[0] != 0:
                return False
            line_vals = command[2] or {}
            if (line_vals.get('display_type') or 'product') != 'product':
                continue
            if 'price_unit' not in line_vals:
                return False
            tax_ids = self._cr_resolve_many2many_command_vals(line_vals.get('tax_ids'))
            if tax_ids is None:
                return False
            product = self.env['product.product'].browse(line_vals.get('product_id'))
            quantity = line_vals.get('quantity', 1.0)
            discount = line_vals.get('discount', 0.0)
            price_unit = line_vals['price_unit'] * (1 - discount / 100.0)
            taxes_res = self.env['account.tax'].browse(tax_ids).compute_all(
                price_unit, currency, quantity, product=product, partner=partner, is_refund=True)
            total += taxes_res['total_included']
        return not currency.compare_amounts(total, reversed_entry.amount_total)

    @api.model
    def _cr_resolve_many2many_command_vals(self, commands):
        """Final ids a many2many creation value (e.g. a line's tax_ids) resolves to: a plain list of ids, or
        a list of Command tuples using only link (4), clear (5) or set (6) -- the shapes a brand new line
        realistically takes. Anything else (create, update, unlink, delete: no existing record to update,
        unlink or delete yet on a line that does not exist) returns None: not confidently resolvable
        without side effects, so the caller treats it as unknown."""
        if commands is None:
            return []
        if not isinstance(commands, (list, tuple)):
            return None
        if commands and not isinstance(commands[0], (list, tuple)):
            return list(commands)
        ids = []
        for command in commands:
            if not isinstance(command, (list, tuple)) or not command:
                return None
            code = command[0]
            if code == 4:
                ids.append(command[1])
            elif code == 5:
                ids = []
            elif code == 6:
                ids = list(command[2])
            else:
                return None
        return ids

    def create_partner_from_xml(self):
        if not self.partner_id and self.xml_supplier_approval:
            info = {}

            invoice_xml = etree.fromstring(base64.b64decode(self.xml_supplier_approval))
            namespaces = invoice_xml.nsmap
            inv_xmlns = namespaces.pop(None)
            namespaces['inv'] = inv_xmlns

            info['vat'] = invoice_xml.xpath(
                "inv:Emisor/inv:Identificacion/inv:Numero", namespaces=namespaces)[0].text

            partner = self.env['res.partner'].search(
                [('vat', '=', info['vat']), ('type', '=', 'contact')], limit=1)
            if len(partner) > 0:
                self.partner_id = partner.id
            else:
                info['name'] = invoice_xml.xpath(
                    "inv:Emisor/inv:Nombre", namespaces=namespaces)[0].text
                phone_node = invoice_xml.xpath("inv:Emisor/inv:Telefono/inv:NumTelefono",
                                                  namespaces=namespaces)
                info['phone'] = phone_node[0].text if phone_node else False
                email_node = invoice_xml.xpath("inv:Emisor/inv:CorreoElectronico",
                                                  namespaces=namespaces)
                info['email'] = email_node[0].text if email_node else False
                info['lang'] = 'es_CR'

                # País
                info['country_id'] = self.env['res.country'].search(
                    [('code', '=', 'CR')], limit=1).id

                ubicacion_node = invoice_xml.xpath("inv:Emisor/inv:Ubicacion", namespaces=namespaces)
                if ubicacion_node:
                # Provincia
                    provincia = invoice_xml.xpath(
                        "inv:Emisor/inv:Ubicacion/inv:Provincia", namespaces=namespaces)[0].text
                    state_id = self.env['res.country.state'].search(
                        [('code', '=', provincia)], limit=1).id
                    info['state_id'] = state_id

                    # Cantón
                    canton = invoice_xml.xpath(
                        "inv:Emisor/inv:Ubicacion/inv:Canton", namespaces=namespaces)[0].text
                    county_id = self.env['res.country.county'].search([('code', '=', canton),
                                                                    ('state_id', '=', state_id)], limit=1).id
                    info['county_id'] = county_id

                    # Distrito
                    distrito = invoice_xml.xpath(
                        "inv:Emisor/inv:Ubicacion/inv:Distrito", namespaces=namespaces)[0].text
                    district_id = self.env['res.country.district'].search([('code', '=', distrito),
                                                                        ('county_id', '=', county_id)], limit=1).id
                    info['district_id'] = district_id
                actividad_economica = invoice_xml.xpath("inv:CodigoActividad", namespaces=namespaces)
                if not actividad_economica:
                    actividad_economica = invoice_xml.xpath("inv:CodigoActividadEmisor", namespaces=namespaces)
                actividad_economica = actividad_economica[0].text
                info["activity_id"] = (
                    self.env["economic.activity"].search([("code", "=", actividad_economica)], limit=1).id
                )
                cliente = self.env['res.partner'].create(info)
                self.get_new_partner_economic_activities(cliente)
                self.partner_id = cliente.id
    
    def get_new_partner_economic_activities(self, partner):
        if self.company_id.frm_ws_ambiente == 'disabled':
            return
        json_response = api_facturae.get_economic_activities(partner)
        if json_response["status"] == 200:
            activities = json_response["activities"]
            a_codes_with_ciiu3 = []
            a_codes_without_ciiu3 = []
            a_ciiu3 = []
            for activity in activities:
                if activity["estado"] == "A":
                    ciiu3_list = activity.get("ciiu3") or []
                    codigo = activity.get("codigo")
                    if ciiu3_list:
                        a_codes_with_ciiu3.append(codigo)
                        a_ciiu3.append(ciiu3_list[0]["codigo"])
                        activity_id = self.env["economic.activity"].search([
                            ("code", "=", str(codigo)),
                            ("ciiu3", "=", str(ciiu3_list[0].get("codigo")))
                        ], limit=1).id
                    else:
                        a_codes_without_ciiu3.append(codigo)
                        activity_id = self.env["economic.activity"].search([
                            ("code", "=", str(codigo))
                        ], limit=1).id
                    if activity.get("tipo") == "P":
                        partner.activity_id = activity_id
            acts_with = (
                self.env["economic.activity"].with_context(active_test=False).search(
                    [("code", "in", a_codes_with_ciiu3), ("ciiu3", "in", a_ciiu3)]
                ) if a_codes_with_ciiu3 else self.env["economic.activity"].browse()
            )
            acts_without = (
                self.env["economic.activity"].with_context(active_test=False).search(
                    [("code", "in", a_codes_without_ciiu3)]
                ) if a_codes_without_ciiu3 else self.env["economic.activity"].browse()
            )
            economic_activities = acts_with | acts_without
            economic_activities.active = True
            partner.economic_activities_ids = economic_activities
            partner.name = json_response["name"]

    def _xml_download_hash_get(self):
        """The secret that opens the XML download of this invoice; it is made once, at random, and never derived from the
        id or the consecutive number, so nobody can guess the link of another invoice."""
        self.ensure_one()
        invoice = self.sudo()
        if not invoice.xml_download_hash:
            invoice.xml_download_hash = secrets.token_urlsafe(32)
        return invoice.xml_download_hash

    def _xml_attachments(self):
        """The signed XML and the answer of the tax office of this invoice, the only files the download may give."""
        self.ensure_one()
        invoice = self.sudo()
        if not invoice.number_electronic or not invoice.tipo_documento:
            return self.env['ir.attachment']
        names = {
            'xml_comprobante': invoice.tipo_documento + '_' + invoice.number_electronic + '.xml',
            'xml_respuesta_tributacion': 'AHC_' + invoice.number_electronic + '.xml',
        }
        found = self.env['ir.attachment'].sudo()
        for field, name in names.items():
            found |= found.search([('res_model', '=', invoice._name), ('res_id', '=', invoice.id),
                                   ('res_field', '=', field), ('name', '=', name)], limit=1)
        return found

    def get_xml_document(self, invoice_id):
        invoice = self.env['account.move'].sudo().browse(invoice_id)
        return f'/cr_einvoice/download/{invoice._xml_download_hash_get()}'
