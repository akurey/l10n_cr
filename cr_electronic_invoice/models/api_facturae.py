import requests
import datetime
import json
from . import fe_enums
from .identification import LEGAL_ID_CODE, clean_clave, clean_identification, is_legal_id
from .reference_code import REP_PAYMENT_CODE
import io
import re
import os
import base64
import logging
import pytz
import time
import phonenumbers
import random
from cryptography.hazmat.primitives.serialization import pkcs12 as crypto_pkcs12
from cryptography.hazmat.backends import default_backend

from odoo import _, tools
from odoo.exceptions import AccessError, UserError
from xml.sax.saxutils import escape
from ..xades.context2 import POLICY_V44, XAdESContext2, PolicyId2, create_xades_epes_signature

from lxml import etree


# PARA VALIDAR JSON DE RESPUESTA
# from .. import extensions

_logger = logging.getLogger(__name__)

# Seconds to wait for Hacienda's reception API (token, send and status query). Without a limit a
# hanging connection blocks the cron, or the user who pressed the button, for good.
HACIENDA_TIMEOUT = 30


class HaciendaUnavailable(UserError):
    """Hacienda could not be reached or failed on its side (no connection, timeout, HTTP 5xx).

    The document itself may be fine: it goes back to the queue and is sent again later, unlike
    the other errors, which need someone to fix the document or the configuration.
    """


def sign_xml(cert, password, xml, policy_id=POLICY_V44):
    """Sign the receipt with an XAdES-EPES signature under the signature policy in force (Anexo 2 v4.4).

    The digest of the policy is never downloaded while signing: only the policies in PolicyId2.cache
    can be used.
    """
    if policy_id not in PolicyId2.cache:
        raise UserError(_(
            'No se puede firmar el comprobante: la política de firma %s no es una de las conocidas por el '
            'módulo de factura electrónica.', policy_id))
    root = etree.fromstring(xml)
    signature = create_xades_epes_signature()

    policy = PolicyId2()
    policy.id = policy_id

    root.append(signature)
    ctx = XAdESContext2(policy)
    private_key, certificate = load_p12(cert, password)
    ctx.x509 = certificate
    ctx.public_key = certificate.public_key()
    ctx.private_key = private_key
    ctx.sign(signature)

    return etree.tostring(root, encoding='UTF-8', method='xml', xml_declaration=True, with_tail=False)


def get_time_hacienda():
    now_utc = datetime.datetime.now(pytz.timezone('UTC'))
    now_cr = now_utc.astimezone(pytz.timezone('America/Costa_Rica'))
    date_cr = now_cr.strftime("%Y-%m-%dT%H:%M:%S-06:00")

    return date_cr


# Utilizada para establecer un limite de caracteres en la cedula del cliente, no mas de 20
# de lo contrario hacienda lo rechaza
def limit(texto, limit):
    return (texto[:limit - 3] + '...') if len(texto) > limit else texto


def get_mr_sequencevalue(inv):
    # '''Verificamos si el ID del mensaje receptor es válido'''
    mr_mensaje_id = int(inv.state_invoice_partner)
    if mr_mensaje_id is None:
        raise UserError(_('No se ha proporcionado un ID válido para el MR.'))
    if mr_mensaje_id < 1 or mr_mensaje_id > 3:
        raise UserError(_('El ID del mensaje receptor es inválido.'))

    if inv.state_invoice_partner == '1':
        detalle_mensaje = 'Aceptado'
        tipo = 1
        tipo_documento = fe_enums.TipoDocumento['CCE']
        sequence = inv.env['ir.sequence'].next_by_code(
            'sequence.electronic.doc.confirmation')

    elif inv.state_invoice_partner == '2':
        detalle_mensaje = 'Aceptado parcial'
        tipo = 2
        tipo_documento = fe_enums.TipoDocumento['CPCE']
        sequence = inv.env['ir.sequence'].next_by_code(
            'sequence.electronic.doc.partial.confirmation')
    else:
        detalle_mensaje = 'Rechazado'
        tipo = 3
        tipo_documento = fe_enums.TipoDocumento['RCE']
        sequence = inv.env['ir.sequence'].next_by_code(
            'sequence.electronic.doc.reject')

    return {'detalle_mensaje': detalle_mensaje, 'tipo': tipo, 'tipo_documento': tipo_documento, 'sequence': sequence}


def get_consecutivo_hacienda(tipo_documento, consecutivo, sucursal_id, terminal_id):

    tipo_doc = fe_enums.TipoDocumento[tipo_documento]

    inv_consecutivo = str(consecutivo).zfill(10)
    inv_sucursal = str(sucursal_id).zfill(3)
    inv_terminal = str(terminal_id).zfill(5)

    consecutivo_mh = inv_sucursal + inv_terminal + tipo_doc + inv_consecutivo

    return consecutivo_mh


def get_clave_hacienda(doc, tipo_documento, consecutivo, sucursal_id, terminal_id, situacion='normal'):
    if tipo_documento == 'REP':
        original_doc = doc
        doc = doc.move_id
        
    if tipo_documento != 'disabled':
        tipo_doc = fe_enums.TipoDocumento[tipo_documento]

        # '''Verificamos si el consecutivo indicado corresponde a un numero'''
        inv_consecutivo = re.sub('[^0-9]', '', consecutivo)
        if len(inv_consecutivo) != 10:
            raise UserError(_('La numeración debe de tener 10 dígitos'))

        # '''Verificamos la sucursal y terminal'''
        inv_sucursal = re.sub('[^0-9]', '', str(sucursal_id)).zfill(3)
        inv_terminal = re.sub('[^0-9]', '', str(terminal_id)).zfill(5)

        # '''Armamos el consecutivo pues ya tenemos los datos necesarios'''
        consecutivo_mh = inv_sucursal + inv_terminal + tipo_doc + inv_consecutivo

        if not doc.company_id.identification_id:
            raise UserError(_('Seleccione el tipo de identificación del emisor en el pérfil de la compañía'))

        # '''Obtenemos el número de identificación del Emisor y lo validamos númericamente'''
        inv_cedula = clean_identification(doc.company_id.vat, doc.company_id.identification_id.code)

        # '''Validamos el largo de la cadena númerica de la cédula del emisor'''
        if doc.company_id.identification_id.code == '01' and len(inv_cedula) != 9:
            raise UserError(_('La Cédula Física del emisor debe de tener 9 dígitos'))
        elif doc.company_id.identification_id.code == LEGAL_ID_CODE and not is_legal_id(inv_cedula):
            raise UserError(_('La Cédula Jurídica del emisor debe de tener 10 caracteres: 4 dígitos '
                              'y un consecutivo de 6 dígitos o letras'))
        elif doc.company_id.identification_id.code == '03' and len(inv_cedula) not in (11, 12):
            raise UserError(_('La identificación DIMEX del emisor debe de tener 11 o 12 dígitos'))
        elif doc.company_id.identification_id.code == '04' and len(inv_cedula) != 10:
            raise UserError(_('La identificación NITE del emisor debe de tener 10 dígitos'))

        inv_cedula = str(inv_cedula).zfill(12)

        # '''Limitamos la cedula del emisor a 20 caracteres o nos dará error'''
        cedula_emisor = limit(inv_cedula, 20)

        # '''Validamos la situación del comprobante electrónico'''
        situacion_comprobante = fe_enums.SituacionComprobante.get(situacion)
        if not situacion_comprobante:
            raise UserError(_(f'La situación indicada para el comprobante electŕonico es inválida: {situacion}'))

        # '''Creamos la fecha para la clave'''
        dia = str(doc.invoice_date.day).zfill(2) if tipo_documento != 'REP' else str(original_doc.date.day).zfill(2)
        mes = str(doc.invoice_date.month).zfill(2) if tipo_documento != 'REP' else str(original_doc.date.month).zfill(2)
        anno = str(doc.invoice_date.year)[2:] if tipo_documento != 'REP' else str(original_doc.date.year)[2:]
        cur_date = dia + mes + anno

        phone = phonenumbers.parse(doc.company_id.phone,
                                doc.company_id.country_id and doc.company_id.country_id.code or 'CR')
        codigo_pais = str(phone and phone.country_code or 506)


        # '''Creamos un código de seguridad random'''
        codigo_seguridad = str(random.randint(1, 99999999)).zfill(8)

        clave_hacienda = codigo_pais + cur_date + cedula_emisor + \
            consecutivo_mh + situacion_comprobante + codigo_seguridad

        return {'length': len(clave_hacienda), 'clave': clave_hacienda, 'consecutivo': consecutivo_mh}


'''Variables para poder manejar el Refrescar del Token'''
last_tokens = {}
last_tokens_time = {}
last_tokens_expire = {}
last_tokens_refresh = {}


def check_einvoice_sender(env):
    """Signing with the company's key and talking to Hacienda is for who bills (or an administrator). The scheduled
    sending, and what the website or a point of sale send through it, run as the system."""
    if not (env.su or env.user.has_group('account.group_account_invoice') or env.user.has_group('base.group_system')):
        raise AccessError(_('Only users who invoice may sign electronic documents and send them to Hacienda.'))


def get_token_hacienda(inv, tipo_ambiente):
    global last_tokens
    global last_tokens_time
    global last_tokens_expire
    global last_tokens_refresh

    # Compound key: besides the company, the environment (staging/production)
    # and the credentials used must be part of the cache key. Otherwise a
    # token obtained under one environment/credentials would be reused after
    # the user switches environment or fixes the username/password, sending
    # documents with a token that doesn't match where they're being sent.
    check_einvoice_sender(inv.env)
    # sudo: the password is for administrators to read, and for whoever sends a document to log in with
    password = inv.company_id.sudo().frm_ws_password
    key = (inv.company_id.id, tipo_ambiente, inv.company_id.frm_ws_identificador, password)

    token = last_tokens.get(key, False)
    token_time = last_tokens_time.get(key, False)
    token_expire = last_tokens_expire.get(key, 0)
    current_time = time.time()

    if token and (current_time - token_time < token_expire - 10):
        token_hacienda = token
    else:
        headers = {}
        data = {'client_id': tipo_ambiente,
                'client_secret': '',
                'grant_type': 'password',
                'username': inv.company_id.frm_ws_identificador,
                'password': password}

        # establecer el ambiente al cual me voy a conectar
        endpoint = fe_enums.UrlHaciendaToken[tipo_ambiente]

        try:
            # enviando solicitud post y guardando la respuesta como un objeto json
            response = requests.request(
                "POST", endpoint, data=data, headers=headers, timeout=HACIENDA_TIMEOUT)
            try:
                response_json = response.json()
            except ValueError:
                response_json = {}

            # F841 local variable 'respuesta' is assigned to but never used
            # respuesta = extensions.response_validator.assert_valid_schema(response_json, 'token.json')

            if response.status_code >= 500:
                raise HaciendaUnavailable(_('Hacienda did not answer the token request (HTTP %s).',
                                            response.status_code))
            if 200 <= response.status_code <= 299:
                token_hacienda = response_json.get('access_token')
                last_tokens[key] = token_hacienda
                last_tokens_time[key] = time.time()
                # A missing expires_in must not cache None: that would blow up the
                # "current_time - token_time < token_expire - 10" check above on the
                # next call (None - 10 raises TypeError). Default to 0 so a token
                # without a reported expiry is simply never considered fresh.
                last_tokens_expire[key] = response_json.get('expires_in') or 0
                last_tokens_refresh[key] = response_json.get('refresh_expires_in')
            else:
                _logger.error('FECR - token_hacienda failed.  error: %s' % (response.status_code))
                # This used to fall through to "return token_hacienda" unassigned
                # (UnboundLocalError): every caller already stopped there, so it still
                # raises, but saying why.
                raise UserError(_(
                    'Hacienda rechazó la solicitud del token (HTTP %(status)s: %(detail)s). Revise '
                    'que el usuario, la contraseña y el ambiente de la compañía correspondan: un '
                    'usuario de pruebas (...@stag.comprobanteselectronicos.go.cr) solo funciona con '
                    'el ambiente Pruebas, y uno de producción (...@prod.comprobanteselectronicos.go.cr) '
                    'con Producción.',
                    status=response.status_code,
                    detail=response_json.get('error_description') or response_json.get('error') or '-'))

        except requests.exceptions.RequestException as e:
            raise HaciendaUnavailable(_('Hacienda could not be reached to get the token: %s', e)) from None

    return token_hacienda


# Hacienda answers at most 50 documents per page of GET /comprobantes
COMPROBANTES_PAGE_SIZE = 50
# A guard against a paging answer that never ends: 20.000 documents
COMPROBANTES_MAX_PAGES = 400
# A clave: country and date, the issuer's identification (alphanumeric for the new cedulas juridicas),
# then consecutive, situation and security code
_CLAVE_COMPROBANTE = re.compile(r'\d{9}[0-9A-Z]{12}\d{29}')


def _claves(node):
    """Every key in a GET /comprobantes answer: the documents and, nested in each one, its credit and debit
    notes and its payment receipts."""
    if isinstance(node, dict):
        clave = node.get('clave')
        if isinstance(clave, str) and _CLAVE_COMPROBANTE.fullmatch(clave.upper()):
            yield clave.upper()
        for value in node.values():
            yield from _claves(value)
    elif isinstance(node, list):
        for value in node:
            yield from _claves(value)


def get_issued_consecutives(company, token):
    """The highest consecutive number Hacienda already holds for each (branch, terminal, document type code)
    the company issued, read from GET /comprobantes of the company's environment. The key holds the
    consecutive in positions 22 to 41: branch (3), terminal (5), document type (2) and number (10)."""
    code = company.identification_id.code
    if not code:
        raise UserError(_('Select the type of issuer identification in the company profile'))
    cedula = clean_identification(company.vat, code).zfill(12)
    endpoint = fe_enums.UrlHaciendaComprobantes[company.frm_ws_ambiente]
    headers = {'Authorization': 'Bearer ' + token}
    highest = {}
    offset = 0
    for _page in range(COMPROBANTES_MAX_PAGES):
        try:
            response = requests.get(endpoint, headers=headers, timeout=HACIENDA_TIMEOUT, params={
                'emisor': code + cedula, 'offset': offset, 'limit': COMPROBANTES_PAGE_SIZE})
        except requests.exceptions.RequestException as e:
            raise HaciendaUnavailable(_('Hacienda could not be reached to list the documents: %s', e)) from None
        if response.status_code >= 500:
            raise HaciendaUnavailable(_('Hacienda did not answer the list of documents (HTTP %s).',
                                        response.status_code))
        if response.status_code not in (200, 206):
            raise UserError(_('Hacienda refused the list of documents (HTTP %(status)s: %(detail)s).',
                              status=response.status_code,
                              detail=response.headers.get('X-Error-Cause') or '-'))
        try:
            page = response.json()
        except ValueError:
            page = None
        if page is None:
            page = []
        if not isinstance(page, list):
            raise UserError(_('Hacienda answered the list of documents in an unexpected format.'))
        for clave in _claves(page):
            if clave[9:21] != cedula:
                continue
            consecutivo = clave[21:41]
            key = (int(consecutivo[0:3]), int(consecutivo[3:8]), consecutivo[8:10])
            highest[key] = max(highest.get(key, 0), int(consecutivo[10:]))
        # Content-Range: "<offset>-<limit>/<total>"
        total = re.search(r'/(\d+)\s*$', response.headers.get('Content-Range') or '')
        offset += len(page)
        if not page or (int(total.group(1)) <= offset if total else len(page) < COMPROBANTES_PAGE_SIZE):
            break
    else:
        # a partial highest number would leave sequences behind while reporting success
        raise UserError(_('Hacienda holds more documents than can be read at once (%s pages). No sequence was '
                          'moved.', COMPROBANTES_MAX_PAGES))
    return highest


def refresh_token_hacienda(tipo_ambiente, token):

    headers = {}
    data = {'client_id': tipo_ambiente,
            'client_secret': '',
            'grant_type': 'refresh_token',
            'refresh_token': token}

    # establecer el ambiente al cual me voy a conectar
    endpoint = fe_enums.UrlHaciendaToken[tipo_ambiente]

    try:
        # enviando solicitud post y guardando la respuesta como un objeto json
        response = requests.request("POST", endpoint, data=data, headers=headers)
        response_json = response.json()
        token_hacienda = response_json.get('access_token')
        return token_hacienda
    except ImportError:
        raise Warning(_('Error Refrescando el Token desde MH'))


def gen_xml_mr_4_4(clave, cedula_emisor, fecha_emision, id_mensaje,
                  detalle_mensaje, cedula_receptor,
                  consecutivo_receptor,
                  monto_impuesto=0, total_factura=0,
                  codigo_actividad=False,
                  condicion_impuesto=False,
                  monto_total_impuesto_acreditar=False,
                  monto_total_gasto_aplicable=False):
    # La clave es alfanumérica: incluye la cédula del emisor, que puede llevar letras.
    if clave:
        mr_clave = clean_clave(clave)
    else:
        mr_clave = False
    if len(mr_clave) != 50:
        raise UserError(_('La clave a utilizar es inválida. Debe contener al menos 50 digitos'))

    # '''Obtenemos el número de identificación del Emisor y lo validamos númericamente'''
    mr_cedula_emisor = clean_identification(cedula_emisor)
    # if len(mr_cedula_emisor) != 12:
    #     mr_cedula_emisor = str(mr_cedula_emisor).zfill(12)
    if mr_cedula_emisor is None:
        raise UserError(_('La cédula del Emisor en el MR es inválida.'))

    mr_fecha_emision = fecha_emision
    if mr_fecha_emision is None:
        raise UserError(_('La fecha de emisión en el MR es inválida.'))

    # '''Verificamos si el ID del mensaje receptor es válido'''
    mr_mensaje_id = int(id_mensaje)
    if mr_mensaje_id < 1 and mr_mensaje_id > 3:
        raise UserError(_('El ID del mensaje receptor es inválido.'))
    elif mr_mensaje_id is None:
        raise UserError(_('No se ha proporcionado un ID válido para el MR.'))

    mr_cedula_receptor = clean_identification(cedula_receptor)
    # if len(mr_cedula_receptor) != 12:
    #     mr_cedula_receptor = str(mr_cedula_receptor).zfill(12)
    if mr_cedula_receptor is None:
        raise UserError(_('No se ha proporcionado una cédula de receptor válida para el MR.'))

    # '''Verificamos si el consecutivo indicado para el mensaje receptor corresponde a numeros'''
    mr_consecutivo_receptor = re.sub('[^0-9]', '', consecutivo_receptor)
    if len(mr_consecutivo_receptor) != 20:
        raise UserError(_('La clave del consecutivo para el mensaje receptor es inválida. '
                        'Debe contener al menos 50 digitos'))

    mr_monto_impuesto = monto_impuesto
    mr_detalle_mensaje = detalle_mensaje
    mr_total_factura = total_factura

    # '''Iniciamos con la creación del mensaje Receptor'''
    sb = StringBuilder()
    sb.append('<MensajeReceptor xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" ')
    sb.append('xmlns="https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/mensajeReceptor" ')
    sb.append('xsi:schemaLocation="https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/mensajeReceptor ')
    # E501 line too long
    sb.append('https://www.hacienda.go.cr/ATV/ComprobanteElectronico/' +
              'docs/esquemas/2016/v4.4/MensajeReceptor_V4.4.xsd">')
    sb.append('<Clave>' + mr_clave + '</Clave>')
    sb.append('<NumeroCedulaEmisor>' + mr_cedula_emisor + '</NumeroCedulaEmisor>')
    sb.append('<FechaEmisionDoc>' + mr_fecha_emision + '</FechaEmisionDoc>')
    sb.append('<Mensaje>' + str(mr_mensaje_id) + '</Mensaje>')

    if mr_detalle_mensaje is not None:
        sb.append('<DetalleMensaje>' + escape(mr_detalle_mensaje) + '</DetalleMensaje>')

    if mr_monto_impuesto is not None and mr_monto_impuesto > 0:
        sb.append('<MontoTotalImpuesto>' + str(mr_monto_impuesto) + '</MontoTotalImpuesto>')

    if codigo_actividad:
        sb.append('<CodigoActividad>' + str(codigo_actividad) + '</CodigoActividad>')

    sb.append('<CondicionImpuesto>' + str(condicion_impuesto) + '</CondicionImpuesto>')

    # TODO: Estar atento a la publicación de Hacienda de cómo utilizar esto
    if monto_total_impuesto_acreditar:
        sb.append('<MontoTotalImpuestoAcreditar>' +
                  str(monto_total_impuesto_acreditar) +
                  '</MontoTotalImpuestoAcreditar>')

    # TODO: Estar atento a la publicación de Hacienda de cómo utilizar esto
    if monto_total_gasto_aplicable:
        sb.append('<MontoTotalDeGastoAplicable>' + str(monto_total_gasto_aplicable) + '</MontoTotalDeGastoAplicable>')

    if mr_total_factura is not None and mr_total_factura > 0:
        sb.append('<TotalFactura>' + str(mr_total_factura) + '</TotalFactura>')
    else:
        raise UserError(_('El monto Total de la Factura para el Mensaje Receptro es inválido'))

    sb.append('<NumeroCedulaReceptor>' + mr_cedula_receptor + '</NumeroCedulaReceptor>')
    sb.append('<NumeroConsecutivoReceptor>' + mr_consecutivo_receptor + '</NumeroConsecutivoReceptor>')
    sb.append('</MensajeReceptor>')

    return str(sb)


def credit_term_days(inv):
    """Days of the invoice's payment term for <PlazoCredito>: the first term line, as in 16.0.
    Odoo 17 renamed account.payment.term.line.days to nb_days; reading the old name raised
    "'account.payment.term.line' object has no attribute 'days'" and blocked validation."""
    lines = inv.invoice_payment_term_id.line_ids
    return lines[:1].nb_days or 0


def store_hacienda_answer(record, xml_answer, key=None):
    """Hacienda's answer (AHC) in the record's own field (an invoice, or a REP payment with its `key`), as ONE
    attachment per electronic key: a later answer to the same key replaces the earlier one, and an answer without its XML
    (the first, right after sending) stores nothing instead of an empty file that the field would then read. The answer
    to ANOTHER key (a rejected FEC sent again with a new key) is never deleted: it leaves the field, so the field reads
    the new one, and stays as an attachment of the document. Without an electronic key the file has no name: nothing is
    stored."""
    key = key if key is not None else getattr(record, 'number_electronic', False)
    if not key:
        return
    record.fname_xml_respuesta_tributacion = fname = 'AHC_' + key + '.xml'
    current = record.env['ir.attachment'].sudo().search([
        ('res_model', '=', record._name), ('res_id', '=', record.id), ('res_field', '=', 'xml_respuesta_tributacion')],
        order='id')
    empty = current.filtered(lambda att: not att.file_size)
    same_key = (current - empty).filtered(lambda att: att.name == fname)
    # Sent again with a new key: the answer to the old key leaves the field at once, even while the new answer has
    # no XML yet, so the field never shows it as the new one.
    (current - empty - same_key).write({'res_field': False})
    empty.unlink()
    if not xml_answer:
        return
    values = {'name': fname, 'datas': xml_answer, 'mimetype': 'text/xml', 'res_name': fname}
    if same_key:
        same_key[-1].write(values)
        (same_key - same_key[-1]).unlink()
    else:
        record.env['ir.attachment'].sudo().create(dict(
            values, type='binary', res_model=record._name, res_id=record.id, res_field='xml_respuesta_tributacion'))


def append_transaction_type(sb, tipo_documento, line):
    """<TipoTransaccion> of a line, right after <UnidadMedida> (v4.4); the electronic ticket's schema has none."""
    if line.get('tipoTransaccion') and tipo_documento in fe_enums.TRANSACTION_TYPE_DOCUMENTS:
        sb.append('<TipoTransaccion>' + str(line['tipoTransaccion']) + '</TipoTransaccion>')


def gen_xml_v4_4(inv, sale_conditions, total_servicio_gravado,
                total_servicio_exento, totalServExonerado,
                total_mercaderia_gravado, total_mercaderia_exento,
                totalMercExonerada, totalOtrosCargos, total_iva_devuelto, base_total,
                total_impuestos, total_descuento, lines,
                otrosCargos, currency_rate, invoice_comments,
                tipo_documento_referencia, numero_documento_referencia,
                fecha_emision_referencia, codigo_referencia, razon_referencia,
                total_servicio_no_sujeto=0.0, total_mercaderia_no_sujeto=0.0):

    numero_linea = 0
    payment_methods_id = []
    # The export invoice (FEE) has no "no sujeto" totals
    has_no_sujeto = inv.tipo_documento != 'FEE' and bool(total_servicio_no_sujeto or total_mercaderia_no_sujeto)

    if inv._name == 'pos.order':
        plazo_credito = '0'
        for payment in inv.payment_ids:
            # En caso que no tenga código definido se colocará el de efectivo para evitar rechazos de documentos
            if not payment.payment_method_id.sequence:
                payment_methods_id.append('01')
            else:
                # Se agrega el campo code en los métodos de pago de Odoo POS
                payment_methods_id.append(str(payment.payment_method_id.sequence))
        cod_moneda = str(inv.company_id.currency_id.name)
    else:
        plazo_credito = str(credit_term_days(inv))
        cod_moneda = str(inv.currency_id.name)

    if inv.tipo_documento == 'FEC':
        issuing_company = inv.partner_id
        receiver_company = inv.company_id.partner_id
    else:
        issuing_company = inv.company_id
        receiver_company = inv.partner_id

    sb = StringBuilder()
    sb.append('<' + fe_enums.tagName[inv.tipo_documento] +
              ' xmlns="' +
              fe_enums.XmlnsHacienda[inv.tipo_documento] + '" ')
    sb.append('xmlns:ds="http://www.w3.org/2000/09/xmldsig#" xmlns:xsd="http://www.w3.org/2001/XMLSchema" ')
    sb.append('xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" ')
    sb.append('xsi:schemaLocation="' + fe_enums.schemaLocation[inv.tipo_documento] + '">')

    sb.append('<Clave>' + inv.number_electronic + '</Clave>')
    sb.append('<ProveedorSistemas>' + issuing_company.vat + '</ProveedorSistemas>')
    # The activities chosen on the invoice win; the partner/company defaults are the fallback
    # (vendor credit/debit notes keep using the company's default activity as issuer)
    if inv._name == 'account.move' and (
            inv.tipo_documento == 'FEC' or inv.move_type in ('out_invoice', 'out_refund')):
        issuer_activity = inv.economic_activity_id or issuing_company.activity_id
        receiver_activity = inv.receiver_economic_activity_id or receiver_company.activity_id
    else:
        issuer_activity = issuing_company.activity_id
        receiver_activity = receiver_company.activity_id
    if inv.tipo_documento != 'FEC':
        sb.append('<CodigoActividadEmisor>' + issuer_activity.code + '</CodigoActividadEmisor>')
    elif issuer_activity.code:
        sb.append('<CodigoActividadEmisor>' + issuer_activity.code + '</CodigoActividadEmisor>')
    # A ticket has no receiver, and neither do the notes that correct one: Hacienda rejects a note whose receiver
    # is not that of the referenced document (-17). 04 is the ticket in the reference document types.
    ticket_note = inv.tipo_documento in ('NC', 'ND') and (
        tipo_documento_referencia == '04' or inv._name == 'account.move' and inv._cr_corrects_a_ticket())
    if inv.tipo_documento not in ['FEE', 'TE'] and not ticket_note and receiver_activity.code:
        sb.append('<CodigoActividadReceptor>' + receiver_activity.code + '</CodigoActividadReceptor>')
    sb.append('<NumeroConsecutivo>' + inv.number_electronic[21:41] + '</NumeroConsecutivo>')
    sb.append('<FechaEmision>' + inv.date_issuance + '</FechaEmision>')
    sb.append('<Emisor>')
    sb.append('<Nombre>' + escape(issuing_company.name) + '</Nombre>')
    sb.append('<Identificacion>')
    sb.append('<Tipo>' + issuing_company.identification_id.code + '</Tipo>')
    sb.append('<Numero>' + issuing_company.vat + '</Numero>')
    sb.append('</Identificacion>')
    append_registro_fiscal_8707(sb, inv)
    if issuing_company.commercial_name:
        sb.append('<NombreComercial>' + escape(str(issuing_company.commercial_name)) + '</NombreComercial>')
    if inv.tipo_documento != 'FEC':
        sb.append('<Ubicacion>')
        sb.append('<Provincia>' + issuing_company.state_id.code + '</Provincia>')
        sb.append('<Canton>' + issuing_company.county_id.code + '</Canton>')
        sb.append('<Distrito>' + issuing_company.district_id.code + '</Distrito>')
        append_barrio(sb, issuing_company.neighborhood_id)
        sb.append('<OtrasSenas>' + otras_senas(issuing_company.street, 250) + '</OtrasSenas>')
        sb.append('</Ubicacion>')
    else:
         sb.append('<OtrasSenasExtranjero>' + otras_senas(issuing_company.street, 300) + '</OtrasSenasExtranjero>')

    if issuing_company.phone:
        phone = phonenumbers.parse(issuing_company.phone, (issuing_company.country_id.code or 'CR'))
        sb.append('<Telefono>')
        sb.append('<CodigoPais>' + str(phone.country_code) + '</CodigoPais>')
        sb.append('<NumTelefono>' + str(phone.national_number) + '</NumTelefono>')
        sb.append('</Telefono>')

    sb.append('<CorreoElectronico>' + str(issuing_company.email) + '</CorreoElectronico>')
    sb.append('</Emisor>')

    if inv.tipo_documento == 'TE' or ticket_note or (inv.tipo_documento == 'NC' and not receiver_company.vat):
        pass
    else:
        vat = clean_identification(receiver_company.vat, receiver_company.identification_id.code)
        if not receiver_company.identification_id:
            if len(vat) == 9:  # cedula fisica
                id_code = '01'
            elif len(vat) == 10:  # cedula juridica
                id_code = '02'
            elif len(vat) == 11 or len(vat) == 12:  # dimex
                id_code = '03'
            else:
                id_code = '05'
        else:
            id_code = receiver_company.identification_id.code

        if receiver_company.name:
            sb.append('<Receptor>')
            sb.append('<Nombre>' + escape(str(receiver_company.name[:99])) + '</Nombre>')
            sb.append('<Identificacion>')
            sb.append('<Tipo>' + id_code + '</Tipo>')
            sb.append('<Numero>' + vat + '</Numero>')
            sb.append('</Identificacion>')

            if inv.tipo_documento != 'FEE':
                if receiver_company.state_id and receiver_company.county_id and receiver_company.district_id:
                    sb.append('<Ubicacion>')
                    sb.append('<Provincia>' + str(receiver_company.state_id.code or '') + '</Provincia>')
                    sb.append('<Canton>' + str(receiver_company.county_id.code or '') + '</Canton>')
                    sb.append('<Distrito>' + str(receiver_company.district_id.code or '') + '</Distrito>')
                    append_barrio(sb, receiver_company.neighborhood_id)

                    sb.append('<OtrasSenas>' + otras_senas(receiver_company.street, 250) + '</OtrasSenas>')
                    sb.append('</Ubicacion>')

                if receiver_company.phone:
                    phone = phonenumbers.parse(receiver_company.phone, (receiver_company.country_id.code or 'CR'))
                    sb.append('<Telefono>')
                    sb.append('<CodigoPais>' + str(phone.country_code) + '</CodigoPais>')
                    sb.append('<NumTelefono>' + str(phone.national_number) + '</NumTelefono>')
                    sb.append('</Telefono>')
                # E501 line too long
                re_match = r'^(\s?[^\s,]+@[^\s,]+\.[^\s,]+\s?,)*(\s?[^\s,]+@[^\s,]+\.[^\s,]+)$'
                match = receiver_company.email and re.match(re_match, receiver_company.email.lower())
                if match:
                    email_receptor = receiver_company.email
                else:
                    email_receptor = 'indefinido@indefinido.com'
                sb.append('<CorreoElectronico>' + email_receptor + '</CorreoElectronico>')

            sb.append('</Receptor>')

    sb.append('<CondicionVenta>' + sale_conditions + '</CondicionVenta>')
    sb.append('<PlazoCredito>' + plazo_credito + '</PlazoCredito>')
    if lines:
        sb.append('<DetalleServicio>')
        
        
        for (k, v) in lines.items():
            numero_linea = numero_linea + 1

            sb.append('<LineaDetalle>')
            sb.append('<NumeroLinea>' + str(numero_linea) + '</NumeroLinea>')

            if inv.tipo_documento == 'FEE' and v.get('partidaArancelaria'):
                sb.append('<PartidaArancelaria>' + str(v['partidaArancelaria']) + '</PartidaArancelaria>')

            if v.get('codigoCabys'):
                sb.append('<CodigoCABYS>' + (v['codigoCabys']) + '</CodigoCABYS>')

            if v.get('codigo'):
                sb.append('<CodigoComercial>')
                sb.append('<Tipo>04</Tipo>')
                sb.append('<Codigo>' + (v['codigo']) + '</Codigo>')
                sb.append('</CodigoComercial>')

            sb.append('<Cantidad>' + str(v['cantidad']) + '</Cantidad>')
            sb.append('<UnidadMedida>' + str(v['unidadMedida']) + '</UnidadMedida>')
            append_transaction_type(sb, inv.tipo_documento, v)
            sb.append('<Detalle>' + str(v['detalle']) + '</Detalle>')
            sb.append('<PrecioUnitario>' + str(v['precioUnitario']) + '</PrecioUnitario>')
            sb.append('<MontoTotal>' + str(v['montoTotal']) + '</MontoTotal>')
            if v.get("montoDescuento"):
                sb.append("<Descuento>")
                sb.append("<MontoDescuento>" + str(v["montoDescuento"]) + "</MontoDescuento>")
                sb.append("<CodigoDescuento" +">" + str(v["codigoDescuento"]) + "</CodigoDescuento>")
                if v.get("codigoDescuento") == "99":
                    sb.append("<CodigoDescuentoOTRO>" + str(v["codigoDescuentoOTRO"]) + "</CodigoDescuentoOTRO>")
                if v.get("naturalezaDescuento"):
                    sb.append("<NaturalezaDescuento>" + str(v["naturalezaDescuento"]) + "</NaturalezaDescuento>")
                sb.append("</Descuento>")
            for extra in v.get("descuentosAdicionales", []):
                sb.append("<Descuento>")
                sb.append("<MontoDescuento>" + str(extra["montoDescuento"]) + "</MontoDescuento>")
                sb.append("<CodigoDescuento>" + extra["codigoDescuento"] + "</CodigoDescuento>")
                if extra.get("codigoDescuentoOTRO"):
                    sb.append("<CodigoDescuentoOTRO>" + str(extra["codigoDescuentoOTRO"]) + "</CodigoDescuentoOTRO>")
                sb.append("<NaturalezaDescuento>" + extra["naturalezaDescuento"] + "</NaturalezaDescuento>")
                sb.append("</Descuento>")

            sb.append('<SubTotal>' + str(v['subtotal']) + '</SubTotal>')

            # TODO: ¿qué es base imponible? ¿porqué podría ser diferente del subtotal?
            # Revisar
            if inv.tipo_documento != 'FEE':
              sb.append('<BaseImponible>' + str(v['subtotal']) + '</BaseImponible>')

            if v.get('impuesto'):
                for (a, b) in v['impuesto'].items():
                    tax_code = str(b['iva_tax_code'])               
                    sb.append('<Impuesto>')
                    sb.append('<Codigo>' + str(b['codigo']) + '</Codigo>')
                    if tax_code.isdigit():
                        sb.append('<CodigoTarifaIVA>' + tax_code + '</CodigoTarifaIVA>')
                    sb.append('<Tarifa>' + str(b['tarifa']) + '</Tarifa>')
                    sb.append('<Monto>' + str(b['monto']) + '</Monto>')

                    
                    if inv.tipo_documento != 'FEE':
                        if b.get('exoneracion'):
                            sb.append('<Exoneracion>')

                            sb.append('<TipoDocumentoEX1>' +
                                      receiver_company.type_exoneration.code +
                                      '</TipoDocumentoEX1>')
                            sb.append('<NumeroDocumento>' +
                                      receiver_company.exoneration_number +
                                      '</NumeroDocumento>')
                            
                            if receiver_company.type_exoneration.code in ['02', '03', '08']:
                                sb.append('<Articulo>' +
                                        receiver_company.exoneration_article +
                                        '</Articulo>')
                                sb.append('<Inciso>' +
                                        receiver_company.exoneration_clause +
                                        '</Inciso>')
        
                            sb.append('<NombreInstitucion>' +
                                      receiver_company.exoneration_issuer.code +
                                      '</NombreInstitucion>')
                            sb.append('<FechaEmisionEX>' +
                                      str(receiver_company.date_issue) + 'T00:00:00-06:00' +
                                      '</FechaEmisionEX>')
                            sb.append('<TarifaExonerada>' +
                                      str(b['exoneracion']['tarifaExonerada']) +
                                      '</TarifaExonerada>')
                            sb.append('<MontoExoneracion>' +
                                      str(b['exoneracion']['montoImpuesto']) +
                                      '</MontoExoneracion>')

                            sb.append('</Exoneracion>')
                    sb.append('</Impuesto>')
                    impuesto_neto = str(v['impuestoNeto'])

            else:
                sb.append('<Impuesto>')
                sb.append('<Codigo>01</Codigo>')
                sb.append('<CodigoTarifaIVA>10</CodigoTarifaIVA>')
                sb.append('<Tarifa>0.0</Tarifa>')
                sb.append('<Monto>0.0</Monto>')
                sb.append('</Impuesto>')
                impuesto_neto = str(float(0.00))
                
            if inv.tipo_documento not in ['FEC', 'FEE']:
                sb.append('<ImpuestoAsumidoEmisorFabrica>' + str(float(0.00)) + '</ImpuestoAsumidoEmisorFabrica>')
            if inv.tipo_documento != 'FEE':    
                sb.append('<ImpuestoNeto>' + impuesto_neto + '</ImpuestoNeto>')
            sb.append('<MontoTotalLinea>' + str(v['montoTotalLinea']) + '</MontoTotalLinea>')
            sb.append('</LineaDetalle>')
        sb.append('</DetalleServicio>')

    if otrosCargos:
        sb.append('<OtrosCargos>')
        for otro_cargo in otrosCargos:
            sb.append('<TipoDocumento>' + str(otrosCargos[otro_cargo]['TipoDocumento']) + '</TipoDocumento>')

            if otrosCargos[otro_cargo].get('NumeroIdentidadTercero'):
                sb.append('<NumeroIdentidadTercero>' +
                          str(otrosCargos[otro_cargo]['NumeroIdentidadTercero']) +
                          '</NumeroIdentidadTercero>')

            if otrosCargos[otro_cargo].get('NombreTercero'):
                sb.append('<NombreTercero>' + str(otrosCargos[otro_cargo]['NombreTercero']) + '</NombreTercero>')

            sb.append('<Detalle>' + str(otrosCargos[otro_cargo]['Detalle']) + '</Detalle>')

            if otrosCargos[otro_cargo].get('Porcentaje'):
                sb.append('<Porcentaje>' + str(otrosCargos[otro_cargo]['Porcentaje']) + '</Porcentaje>')

            sb.append('<MontoCargo>' + str(otrosCargos[otro_cargo]['MontoCargo']) + '</MontoCargo>')
        sb.append('</OtrosCargos>')

    sb.append('<ResumenFactura>')
    sb.append('<CodigoTipoMoneda>')
    sb.append('<CodigoMoneda>' + cod_moneda + '</CodigoMoneda>')
    sb.append('<TipoCambio>' + str(currency_rate) + '</TipoCambio>')
    sb.append('</CodigoTipoMoneda>')

    sb.append('<TotalServGravados>' + str(total_servicio_gravado) + '</TotalServGravados>')
    sb.append('<TotalServExentos>' + str(total_servicio_exento) + '</TotalServExentos>')

    if inv.tipo_documento != 'FEE':
        sb.append('<TotalServExonerado>' + str(totalServExonerado) + '</TotalServExonerado>')
    if has_no_sujeto:
        sb.append('<TotalServNoSujeto>' + str(total_servicio_no_sujeto) + '</TotalServNoSujeto>')

    sb.append('<TotalMercanciasGravadas>' + str(total_mercaderia_gravado) + '</TotalMercanciasGravadas>')
    sb.append('<TotalMercanciasExentas>' + str(total_mercaderia_exento) + '</TotalMercanciasExentas>')

    if inv.tipo_documento != 'FEE':
        sb.append('<TotalMercExonerada>' + str(totalMercExonerada) + '</TotalMercExonerada>')
    if has_no_sujeto:
        sb.append('<TotalMercNoSujeta>' + str(total_mercaderia_no_sujeto) + '</TotalMercNoSujeta>')

    sb.append('<TotalGravado>' + str(round(total_servicio_gravado + total_mercaderia_gravado, 5)) + '</TotalGravado>')
    sb.append('<TotalExento>' + str(round(total_servicio_exento + total_mercaderia_exento, 5)) + '</TotalExento>')

    if inv.tipo_documento != 'FEE':
        sb.append('<TotalExonerado>' + str(round(totalServExonerado + totalMercExonerada, 5)) + '</TotalExonerado>')
    if has_no_sujeto:
        sb.append('<TotalNoSujeto>' + str(round(total_servicio_no_sujeto + total_mercaderia_no_sujeto, 5)) +
                  '</TotalNoSujeto>')

    sb.append('<TotalVenta>' +
              str(round(total_servicio_gravado +
                        total_mercaderia_gravado +
                        total_servicio_exento +
                        total_mercaderia_exento +
                        totalServExonerado +
                        totalMercExonerada +
                        total_servicio_no_sujeto +
                        total_mercaderia_no_sujeto, 5)) +
              '</TotalVenta>')
    sb.append('<TotalDescuentos>' + str(round(total_descuento, 5)) + '</TotalDescuentos>')
    sb.append('<TotalVentaNeta>' + str(round(base_total, 5)) + '</TotalVentaNeta>')
    
    append_tax_breakdown(sb, charged_tax_breakdown(lines))
        
    sb.append('<TotalImpuesto>' + str(round(total_impuestos, 5)) + '</TotalImpuesto>')

    if total_iva_devuelto:
        sb.append('<TotalIVADevuelto>' + str(round(total_iva_devuelto, 5)) + '</TotalIVADevuelto>')

    sb.append('<TotalOtrosCargos>' + str(totalOtrosCargos) + '</TotalOtrosCargos>')

    total_comprobante = round(base_total + total_impuestos + totalOtrosCargos - total_iva_devuelto, 5)
    if inv._name == 'pos.order':
        payments = [(code, None) for code in payment_methods_id]
    else:
        payments = inv._cr_payment_method_totals(total_comprobante, total_iva_devuelto)
    for code, amount in payments:
        sb.append('<MedioPago>')
        sb.append('<TipoMedioPago>' + code + '</TipoMedioPago>')
        # "Otros" has to say what it is
        if code == '99':
            sb.append('<MedioPagoOtros>Otros medios de pago</MedioPagoOtros>')
        if amount is not None:
            sb.append('<TotalMedioPago>' + str(amount) + '</TotalMedioPago>')
        sb.append('</MedioPago>')

    sb.append('<TotalComprobante>' + str(total_comprobante) + '</TotalComprobante>')

    sb.append('</ResumenFactura>')

    if tipo_documento_referencia:
        append_reference_info(sb, inv, tipo_documento_referencia, numero_documento_referencia,
                              fecha_emision_referencia, codigo_referencia, razon_referencia)
    if invoice_comments:
        sb.append('<Otros>')
        sb.append('<OtroTexto>' + tools.html2plaintext(str(invoice_comments))[0:500] + '</OtroTexto>')
        sb.append('</Otros>')

    sb.append('</' + fe_enums.tagName[inv.tipo_documento] + '>')

    return sb


def append_barrio(sb, neighborhood):
    # <Barrio> is optional and Hacienda only accepts 5 to 50 characters; shorter names are left out.
    name = (neighborhood.name or '').strip()
    if 5 <= len(name) <= 50:
        sb.append('<Barrio>' + escape(name) + '</Barrio>')


def append_registro_fiscal_8707(sb, inv):
    """<Registrofiscal8707>, in <Emisor> right after <Identificacion>: the company's alcoholic
    beverages register (Law 8707), required by Hacienda when the document invoices CABYS codes of
    alcoholic beverages. A branch without its own register uses its main company's. On an FEC the issuer
    is the supplier, so the company's register does not apply."""
    company = inv.company_id
    register = (company.registro_fiscal_8707 or company.root_id.registro_fiscal_8707 or '').strip()
    if register and inv.tipo_documento != 'FEC':
        sb.append('<Registrofiscal8707>' + escape(register) + '</Registrofiscal8707>')


def otras_senas(street, max_length):
    # Hacienda requires 5 characters at least: a shorter address is sent as "No Aplica".
    text = (street or '').strip()
    return escape(text[:max_length] if len(text) >= 5 else 'No Aplica')


def charged_tax_breakdown(lines):
    """The tax charged by the detail lines, per tax code and rate: Monto minus the MontoImpuesto exonerated,
    like ImpuestoNeto (a gross figure would not add up to TotalImpuesto). Hacienda requires the breakdown
    whenever a line charges tax, exoneration or not (-487). A code left at zero by an exoneration is left out,
    so a document exonerated in full carries no breakdown, as Hacienda accepts it; a code at zero because of
    its rate (0 %, as on an export) is kept, as it always was."""
    summary, exonerated = {}, set()
    for line in (lines or {}).values():
        for tax in (line.get('impuesto') or {}).values():
            code = str(tax['iva_tax_code'])
            exoneration = float((tax.get('exoneracion') or {}).get('montoImpuesto') or 0)
            if exoneration:
                exonerated.add(code)
            entry = summary.setdefault(code, {'Codigo': str(tax['codigo']), 'CodigoTarifaIVA': code,
                                              'TotalMontoImpuesto': 0.0})
            entry['TotalMontoImpuesto'] += float(tax['monto']) - exoneration
    return {code: tax for code, tax in summary.items()
            if round(tax['TotalMontoImpuesto'], 5) or code not in exonerated}


# Function to generate "Recibo Electronico de Pago" document
def append_tax_breakdown(sb, tax_summary):
    """<TotalDesgloseImpuesto>: one element per tax and rate (the XSD allows up to 1000, each
    holding a single Codigo / CodigoTarifaIVA / TotalMontoImpuesto). All rates used to go in a
    single element, which Hacienda rejects as soon as a document has two VAT rates."""
    for tax in tax_summary.values():
        sb.append('<TotalDesgloseImpuesto>')
        sb.append('<Codigo>' + tax['Codigo'] + '</Codigo>')
        sb.append('<CodigoTarifaIVA>' + tax['CodigoTarifaIVA'] + '</CodigoTarifaIVA>')
        sb.append('<TotalMontoImpuesto>' + str(round(tax['TotalMontoImpuesto'], 5)) + '</TotalMontoImpuesto>')
        sb.append('</TotalDesgloseImpuesto>')


def append_reference_info(sb, inv, tipo_documento_referencia, numero_documento_referencia,
                          fecha_emision_referencia, codigo_referencia, razon_referencia):
    """<InformacionReferencia>, in the XSD order. Code 99 "Otros" (notas 9 and 10) carries
    its description in TipoDocRefOTRO / CodigoReferenciaOTRO."""
    sb.append('<InformacionReferencia>')
    sb.append('<TipoDocIR>' + str(tipo_documento_referencia) + '</TipoDocIR>')
    if str(tipo_documento_referencia) == '99':
        sb.append('<TipoDocRefOTRO>' + escape(inv.reference_document_other.strip()) + '</TipoDocRefOTRO>')
    if numero_documento_referencia:  # <Numero> is optional: never write "False" or an empty node
        sb.append('<Numero>' + str(numero_documento_referencia) + '</Numero>')
    sb.append('<FechaEmisionIR>' + fecha_emision_referencia + '</FechaEmisionIR>')
    sb.append('<Codigo>' + str(codigo_referencia) + '</Codigo>')
    if str(codigo_referencia) == '99':
        sb.append('<CodigoReferenciaOTRO>' + escape(inv.reference_code_other.strip()) + '</CodigoReferenciaOTRO>')
    sb.append('<Razon>' + str(razon_referencia) + '</Razon>')
    sb.append('</InformacionReferencia>')


# Nota 5: an invoice on one of these sale conditions is paid through a Recibo Electrónico de
# Pago, which carries the matching "payment" condition. 09 and 11 are only valid on the REP.
REP_SALE_CONDITIONS = {
    '10': '11',  # Venta a crédito en IVA hasta 90 días (Art. 27 LIVA) -> Pago de esa venta
    '08': '09',  # Servicios prestados al Estado -> Pago de servicios prestados al Estado
}


def generate_rep_xml(inv, tipo_documento, sale_conditions, lines, currency_rate,
                    total_servicio_gravado, total_mercaderia_gravado, 
                    total_servicio_exento, total_mercaderia_exento,
                    totalServExonerado, totalMercExonerada, base_total,
                    total_impuestos, total_iva_devuelto, totalOtrosCargos, total_no_sujeto=0.0):
    # The REP has no "no sujeto" totals of its own: they only count in TotalVenta
    issuing_company = inv.company_id
    cod_moneda = str(inv.currency_id.name)
    payment_methods_id = []
    payment_methods_id.append(str(inv.payment_methods_id.sequence))
    plazo_credito = str(credit_term_days(inv))
    cod_moneda = str(inv.currency_id.name)
    id_code = '02'
    vat = clean_identification(inv.company_id.vat, inv.company_id.identification_id.code)
    numero_linea = 0
    # Hacienda rejects a REP whose summary lacks the tax total and breakdown (-54, -487)
    # or whose TotalComprobante then does not add up (-55): same summary as the FE.
    tax_summary = {}
         
    sb = StringBuilder()
    sb.append('<' + fe_enums.tagName[tipo_documento] + ' xmlns="' + fe_enums.XmlnsHacienda[tipo_documento] + '" ')
    sb.append('xmlns:ds="http://www.w3.org/2000/09/xmldsig#" xmlns:xsd="http://www.w3.org/2001/XMLSchema" ')
    sb.append('xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" ')
    sb.append('xsi:schemaLocation="' + fe_enums.schemaLocation[tipo_documento] + '">')

    sb.append('<Clave></Clave>')
    sb.append('<ProveedorSistemas>' + issuing_company.vat + '</ProveedorSistemas>')
    sb.append('<NumeroConsecutivo></NumeroConsecutivo>')
    sb.append('<FechaEmision></FechaEmision>')
    sb.append('<Emisor>')
    sb.append('<Nombre>' + escape(issuing_company.name) + '</Nombre>')
    sb.append('<Identificacion>')
    sb.append('<Tipo>' + issuing_company.identification_id.code + '</Tipo>')
    sb.append('<Numero>' + issuing_company.vat + '</Numero>')
    sb.append('</Identificacion>')
    sb.append('<CorreoElectronico>' + str(issuing_company.email) + '</CorreoElectronico>')
    sb.append('</Emisor>')
    sb.append('<Receptor>')
    sb.append('<Nombre>' + escape(str(inv.partner_id.name[:99])) + '</Nombre>')
    sb.append('<Identificacion>')
    sb.append('<Tipo>' + escape(str(inv.partner_id.identification_id.code)) + '</Tipo>')
    sb.append('<Numero>' + inv.partner_id.vat + '</Numero>')
    sb.append('</Identificacion>')
    sb.append('</Receptor>')
    sb.append('<CondicionVenta>' + sale_conditions + '</CondicionVenta>')
    
    if lines:
        sb.append('<DetalleServicio>')

        for (k, v) in lines.items():
            numero_linea = numero_linea + 1

            sb.append('<LineaDetalle>')
            sb.append('<NumeroLinea>' + str(numero_linea) + '</NumeroLinea>')
            sb.append('<Detalle>' + str(v['detalle']) + '</Detalle>')
            sb.append('<MontoTotal>' + str(v['montoTotal']) + '</MontoTotal>')
            sb.append('<SubTotal>' + str(v['subtotal']) + '</SubTotal>')
            if v.get('impuesto'):
                for (a, b) in v['impuesto'].items():
                    tax_code = str(b['iva_tax_code'])
                    sb.append('<Impuesto>')
                    sb.append('<Codigo>' + str(b['codigo']) + '</Codigo>')
                    if tax_code.isdigit():
                        sb.append('<CodigoTarifaIVA>' + tax_code + '</CodigoTarifaIVA>')
                    sb.append('<Tarifa>' + str(b['tarifa']) + '</Tarifa>')
                    sb.append('<Monto>' + str(b['monto']) + '</Monto>')
                    sb.append('</Impuesto>')
                    if tax_code in tax_summary:
                        tax_summary[tax_code]['TotalMontoImpuesto'] += float(b['monto'])
                    else:
                        tax_summary[tax_code] = {'Codigo': str(b['codigo']), 'CodigoTarifaIVA': tax_code,
                                                 'TotalMontoImpuesto': float(b['monto'])}

                impuesto_neto = str(v['impuestoNeto'])
            else:
                impuesto_neto = str(float(0.00))   
            
            sb.append('<ImpuestoNeto>' + impuesto_neto + '</ImpuestoNeto>')
            sb.append('<MontoTotalLinea>' + str(v['montoTotalLinea']) + '</MontoTotalLinea>')
            sb.append('</LineaDetalle>')
        sb.append('</DetalleServicio>')
        
        sb.append('<ResumenFactura>')
        sb.append('<CodigoTipoMoneda>')
        sb.append('<CodigoMoneda>' + cod_moneda + '</CodigoMoneda>')
        sb.append('<TipoCambio>' + str(currency_rate) + '</TipoCambio>')
        sb.append('</CodigoTipoMoneda>')
        sb.append('<TotalVenta>' +
                str(round(total_servicio_gravado +
                            total_mercaderia_gravado +
                            total_servicio_exento +
                            total_mercaderia_exento +
                            totalServExonerado +
                            totalMercExonerada +
                            total_no_sujeto, 5)) +
                '</TotalVenta>')
        sb.append('<TotalVentaNeta>' + str(round(base_total, 5)) + '</TotalVentaNeta>')
        append_tax_breakdown(sb, tax_summary)
        sb.append('<TotalImpuesto>' + str(round(total_impuestos, 5)) + '</TotalImpuesto>')
        payment_method_length = len(payment_methods_id)
        for payment_method_counter in range(payment_method_length):
            sb.append('<MedioPago>')
            sb.append('<TipoMedioPago>' + payment_methods_id[payment_method_counter] + '</TipoMedioPago>')
            sb.append('</MedioPago>')
        
        sb.append('<TotalComprobante>' +
                str(round(base_total + total_impuestos + totalOtrosCargos - total_iva_devuelto, 5)) +
                '</TotalComprobante>')

        sb.append('</ResumenFactura>')
        
        sb.append('<InformacionReferencia>')
        sb.append('<TipoDocIR>' + str(fe_enums.TipoDocumento[inv.tipo_documento]) + '</TipoDocIR>')
        sb.append('<Numero>' + inv.number_electronic + '</Numero>')
        sb.append('<FechaEmisionIR>' + inv.date_issuance + '</FechaEmisionIR>')
        sb.append('<Codigo>' + REP_PAYMENT_CODE + '</Codigo>')
        sb.append('<Razon>Recibo Electrónico de Pago de la factura' + inv.number_electronic +'</Razon>')
        sb.append('</InformacionReferencia>')
        
        sb.append('</' + fe_enums.tagName[tipo_documento] + '>')
         
        return sb

    
# Funcion para enviar el XML al Ministerio de Hacienda
def send_xml_fe(inv, token, date, xml, tipo_ambiente):
    headers = {'Authorization': 'Bearer ' +
               token, 'Content-type': 'application/json'}

    # establecer el ambiente al cual me voy a conectar
    endpoint = fe_enums.UrlHaciendaRecepcion[tipo_ambiente]

    xml_base64 = string_to_base64(xml)

    data = {'clave': inv.number_electronic,
            'fecha': date,
            'emisor': {
                'tipoIdentificacion': inv.company_id.identification_id.code,
                'numeroIdentificacion': inv.company_id.vat
            },
            'comprobanteXml': xml_base64
            }
    if inv.partner_id and inv.partner_id.vat:
        if not inv.partner_id.identification_id:
            if len(inv.partner_id.vat) == 9:  # cedula fisica
                id_code = '01'
            elif len(inv.partner_id.vat) == 10:  # cedula juridica
                id_code = '02'
            elif len(inv.partner_id.vat) == 11 or len(inv.partner_id.vat) == 12:  # dimex
                id_code = '03'
            else:
                id_code = '05'
        else:
            id_code = inv.partner_id.identification_id.code

        data['receptor'] = {'tipoIdentificacion': id_code,
                            'numeroIdentificacion': inv.partner_id.vat}

    json_hacienda = json.dumps(data)

    try:
        # enviando solicitud post y guardando la respuesta como un objeto json
        response = requests.request("POST", endpoint, data=json_hacienda, headers=headers,
                                    timeout=HACIENDA_TIMEOUT)

        # Verificamos el codigo devuelto, si es distinto de 202 es porque hacienda nos está devolviendo algun error
        if response.status_code >= 500:
            # Hacienda is down, not refusing the document: back to the queue (HaciendaUnavailable)
            raise HaciendaUnavailable(_('Hacienda did not answer the document (HTTP %s).', response.status_code))
        if response.status_code != 202:
            error_caused_by = response.headers.get(
                'X-Error-Cause') if 'X-Error-Cause' in response.headers else ''
            error_caused_by += response.headers.get('validation-exception', '')
            _logger.error('Status: {}, Text {}'.format(
                response.status_code, error_caused_by))

            return {'status': response.status_code, 'text': error_caused_by}
        else:
            # respuesta_hacienda = response.status_code
            return {'status': response.status_code, 'text': response.reason}
            # return respuesta_hacienda

    except requests.exceptions.RequestException as e:
        raise HaciendaUnavailable(_('Hacienda could not be reached to send the document: %s', e)) from None
    
# Funcion para enviar el XML del REP al Ministerio de Hacienda
def send_xml_rep(inv, clave, token, date, xml, tipo_ambiente):
    headers = {'Authorization': 'Bearer ' +
               token, 'Content-type': 'application/json'}

    # establecer el ambiente al cual me voy a conectar
    endpoint = fe_enums.UrlHaciendaRecepcion[tipo_ambiente]

    xml_base64 = string_to_base64(xml)

    data = {'clave': clave,
            'fecha': date,
            'emisor': {
                'tipoIdentificacion': inv.company_id.identification_id.code,
                'numeroIdentificacion': inv.company_id.vat
            },
            'comprobanteXml': xml_base64
            }
    if inv.partner_id and inv.partner_id.vat:
        if not inv.partner_id.identification_id:
            if len(inv.partner_id.vat) == 9:  # cedula fisica
                id_code = '01'
            elif len(inv.partner_id.vat) == 10:  # cedula juridica
                id_code = '02'
            elif len(inv.partner_id.vat) == 11 or len(inv.partner_id.vat) == 12:  # dimex
                id_code = '03'
            else:
                id_code = '05'
        else:
            id_code = inv.partner_id.identification_id.code

        data['receptor'] = {'tipoIdentificacion': id_code,
                            'numeroIdentificacion': inv.partner_id.vat}
        
    json_hacienda = json.dumps(data)
 
    try:
        # enviando solicitud post y guardando la respuesta como un objeto json
        response = requests.request("POST", endpoint, data=json_hacienda, headers=headers,
                                    timeout=HACIENDA_TIMEOUT)

        # Verificamos el codigo devuelto, si es distinto de 202 es porque hacienda nos está devolviendo algun error
        if response.status_code >= 500:
            # Hacienda is down, not refusing the document: back to the queue (HaciendaUnavailable)
            raise HaciendaUnavailable(_('Hacienda did not answer the document (HTTP %s).', response.status_code))
        if response.status_code != 202:
            error_caused_by = response.headers.get(
                'X-Error-Cause') if 'X-Error-Cause' in response.headers else ''
            error_caused_by += response.headers.get('validation-exception', '')
            _logger.error('Status: {}, Text {}'.format(
                response.status_code, error_caused_by))
            return {'status': response.status_code, 'text': error_caused_by}
        else:
            # respuesta_hacienda = response.status_code
            return {'status': response.status_code, 'text': response.reason}
            # return respuesta_hacienda

    except requests.exceptions.RequestException as e:
        raise HaciendaUnavailable(_('Hacienda could not be reached to send the document: %s', e)) from None


def schema_validator(xml_file, xsd_file) -> bool:
    """ verifies a xml
    :param xml_invoice: Invoice xml
    :param  xsd_file: XSD File Name
    :return:
    """

    xmlschema = etree.XMLSchema(etree.parse(os.path.join(os.path.dirname(__file__), "xsd/" + xsd_file)))

    xml_doc = base64decode(xml_file)
    root = etree.fromstring(xml_doc, etree.XMLParser(remove_blank_text=True))
    result = xmlschema.validate(root)

    return result


# Obtener Attachments para las Facturas Electrónicas
def get_invoice_attachments(invoice, record_id):
    attachments = []

    domain = [('res_model', '=', invoice._name),
              ('res_id', '=', invoice.id),
              ('res_field', '=', 'xml_comprobante'),
              ('name', '=', invoice.tipo_documento + '_' + invoice.number_electronic + '.xml')]
    attachment = invoice.env['ir.attachment'].sudo().search(domain, limit=1)

    if attachment.id:
        # attachment.name = invoice.fname_xml_comprobante
        # attachment.datas_fname = invoice.fname_xml_comprobante
        attach_copy = invoice.env['ir.attachment'].create({'name': invoice.fname_xml_comprobante,
                                                           'type': 'binary',
                                                           'datas': invoice.xml_comprobante,
                                                           'res_name': invoice.fname_xml_comprobante,
                                                           'mimetype': 'text/xml'})
        attachments.append(attach_copy.id)

    domain_resp = [('res_model', '=', invoice._name),
                   ('res_id', '=', invoice.id),
                   ('res_field', '=', 'xml_respuesta_tributacion'),
                   ('name', '=', 'AHC_' + invoice.number_electronic + '.xml')]
    attachment_resp = invoice.env['ir.attachment'].sudo().search(domain_resp, limit=1)

    if attachment_resp.id:
        # attachment_resp.name = invoice.fname_xml_respuesta_tributacion
        # attachment_resp.datas_fname = invoice.fname_xml_respuesta_tributacion
        attach_resp_copy = invoice.env['ir.attachment'].create({'name': invoice.fname_xml_respuesta_tributacion,
                                                                'type': 'binary',
                                                                'datas': invoice.xml_respuesta_tributacion,
                                                                'res_name': invoice.fname_xml_respuesta_tributacion,
                                                                'mimetype': 'text/xml'})
        attachments.append(attach_resp_copy.id)

    return attachments


def parse_xml(name):
    return etree.parse(name).getroot()


# CONVIERTE UN STRING A BASE 64
def string_to_base64(s):
    return base64.b64encode(s).decode()


# TOMA UNA CADENA Y ELIMINA LOS CARACTERES AL INICIO Y AL FINAL
def string_strip(s, start, end):
    return s[start:-end]


# Tomamos el XML y le hacemos el decode de base 64, esto por ahora es solo para probar
# la posible implementacion de la firma en python
def base64decode(string_decode):
    return base64.b64decode(string_decode)


# TOMA UNA CADENA EN BASE64 Y LA DECODIFICA PARA ELIMINAR EL b' Y DEJAR EL STRING CODIFICADO
# DE OTRA MANERA HACIENDA LO RECHAZA
def base64_utf8_decoder(s):
    return s.decode("utf-8")


# CLASE PERSONALIZADA (NO EXISTE EN PYTHON) QUE CONSTRUYE UNA CADENA MEDIANTE APPEND SEMEJANTE
# AL STRINGBUILDER DEL C#
class StringBuilder:
    _file_str = None

    def __init__(self):
        self._file_str = io.StringIO()

    def append(self, str):
        self._file_str.write(str)

    def __str__(self):
        return self._file_str.getvalue()


# The query itself was not answered (session expired, not allowed, slow, too many requests): none of these
# says whether Hacienda has the document.
QUERY_NOT_ANSWERED = (401, 403, 408, 429)


def consulta_clave(clave, token, tipo_ambiente):
    endpoint = fe_enums.UrlHaciendaRecepcion[tipo_ambiente] + clave

    headers = {'Authorization': 'Bearer {}'.format(token),
               'Cache-Control': 'no-cache',
               'Content-Type': 'application/x-www-form-urlencoded'}

    _logger.debug('FECR - consulta_clave - url: %s', endpoint)

    try:
        # response = requests.request("GET", url, headers=headers)
        response = requests.get(endpoint, headers=headers, timeout=HACIENDA_TIMEOUT)

    except requests.exceptions.RequestException as e:
        _logger.error('Exception %s', e)
        return {'status': -1, 'text': 'Excepcion %s' % e}

    if 200 <= response.status_code <= 299:
        response_json = {'status': 200,
                         'ind-estado': response.json().get('ind-estado'),
                         'respuesta-xml': response.json().get('respuesta-xml')}
    elif 400 <= response.status_code <= 499 and response.status_code not in QUERY_NOT_ANSWERED:
        _logger.error('FECR - 400 - consulta_clave failed.  error: %s reason: %s',
                      response.status_code, response.reason)
        response_json = {'status': 400, 'ind-estado': 'error'}
    else:
        _logger.error('FECR - consulta_clave failed.  error: %s',
                      response.status_code)
        response_json = {'status': response.status_code,
                         'text': 'token_hacienda failed: %s' % response.reason}
    return response_json


# Seconds to wait for Hacienda's taxpayer registry: a customer may be waiting on the page.
HACIENDA_LOOKUP_TIMEOUT = 10


def get_economic_activities(company, vat=None, timeout=HACIENDA_LOOKUP_TIMEOUT):
    """Hacienda's public taxpayer registry: name, identification type and economic activities.

    :param company: record whose `vat` is looked up, unless `vat` is given.
    """
    endpoint = "https://api.hacienda.go.cr/fe/ae?identificacion=" + (vat or company.vat)

    headers = {'Cache-Control': 'no-cache',
            'Content-Type': 'application/x-www-form-urlencoded'}

    try:
        response = requests.get(endpoint, headers=headers, timeout=timeout)
    except requests.exceptions.RequestException as e:
        _logger.error('Exception %s', e)
        return {'status': -1, 'text': 'Excepcion %s' % e}

    if 200 <= response.status_code <= 299:
        try:
            answer = response.json()
        except ValueError:
            _logger.warning('FECR - get_economic_activities answered something that is not JSON')
            return {'status': -1, 'text': 'get_economic_activities answered something that is not JSON'}
        _logger.debug('FECR - get_economic_activities response: %s', answer)
        response_json = {'status': 200,
                        'activities': answer.get('actividades'),
                        'name': answer.get('nombre'),
                        'id_type': answer.get('tipoIdentificacion')}
    # elif 400 <= response.status_code <= 499:
    #    response_json = {'status': 400, 'ind-estado': 'error'}
    else:
        _logger.error('FECR - get_economic_activities failed.  error: %s',
                    response.status_code)
        response_json = {'status': response.status_code,
                        'text': 'get_economic_activities failed: %s' % response.reason}
    return response_json


def rejection_detail(respuesta_xml):
    """Hacienda's explanation (DetalleMensaje) from its base64 answer XML; '' when there is none."""
    if not respuesta_xml:
        return ''
    try:
        decoded = base64.b64decode(respuesta_xml).decode('utf-8')
    except (ValueError, UnicodeDecodeError):
        return ''
    return decoded.partition('<DetalleMensaje>')[2].partition('</DetalleMensaje>')[0].strip()


def consulta_documentos(self, inv, env, token_m_h, date_cr, xml_firmado):
    if (inv.move_type in ['in_invoice', 'in_refund']) and (inv.tipo_documento != 'FEC'):
        clave = inv.number_electronic + "-" + inv.consecutive_number_receiver
    else:
        clave = inv.number_electronic

    response_json = consulta_clave(clave, token_m_h, env)
    _logger.debug(response_json)
    estado_m_h = response_json.get('ind-estado')
    if not estado_m_h:
        # No answer (Hacienda down, timeout): keep the state; clearing it made the next check mail the
        # customer again.
        _logger.warning('E-INV CR - Hacienda gave no state for %s: %s', clave, response_json.get('status'))
        return

    if response_json.get('status') == 400:
        # Hacienda refused the query (the document is not listed): that is no news about it, whatever its state
        _logger.warning('E-INV CR - %s keeps its state: Hacienda refused the query', clave)
        return

    # Siempre sin importar el estado se actualiza la fecha de acuerdo a la devuelta por Hacienda y
    # se carga el xml devuelto por Hacienda
    # The state before this check decides below whether the acceptance e-mail goes out: reading it again after
    # the update (as this block used to) made it always the new state, so no e-mail was ever sent from here.
    last_state = inv.state_tributacion
    vals = {'state_tributacion': estado_m_h}
    if estado_m_h == 'rechazado':
        # Written with the state, so the alert to the company already says why.
        vals['einvoice_error_detail'] = rejection_detail(response_json.get('respuesta-xml')) or \
            _('Hacienda rejected the document without a detail. See its answer XML.')
    inv.write(vals)
    if inv.move_type in ['out_invoice', 'out_refund']:
        # The "check Hacienda" button passes no date: keep the issue date the document was sent with.
        if date_cr:
            inv.date_issuance = date_cr
        if xml_firmado:
            inv.fname_xml_comprobante = inv.tipo_documento + inv.number_electronic + '.xml'

            # inv.xml_comprobante = xml_firmado
            self.env['ir.attachment'].sudo().create({'name': inv.fname_xml_comprobante,
                                                     'type': 'binary',
                                                     'datas': xml_firmado,
                                                     'res_model': self._name,
                                                     'res_id': inv.id,
                                                     'res_field': 'xml_comprobante',
                                                     'res_name': inv.fname_xml_comprobante,
                                                     'mimetype': 'text/xml'})
    elif inv.move_type in ['in_invoice', 'in_refund']:
        if xml_firmado:
            inv.fname_xml_comprobante = 'AHC_' + inv.number_electronic + '.xml'

            # inv.xml_comprobante = xml_firmado
            self.env['ir.attachment'].sudo().create({'name': inv.fname_xml_comprobante,
                                                     'type': 'binary',
                                                     'datas': xml_firmado,
                                                     'res_model': self._name,
                                                     'res_id': inv.id,
                                                     'res_field': 'xml_comprobante',
                                                     'res_name': inv.fname_xml_comprobante,
                                                     'mimetype': 'text/xml'})

    # Si fue aceptado o rechazado por haciendo se carga la respuesta
    if (estado_m_h in ['aceptado', 'rechazado']) or (inv.move_type in ['out_invoice', 'out_refund']):
        store_hacienda_answer(inv, response_json.get('respuesta-xml'))

    # Si fue aceptado por Hacienda y es un factura de cliente o nota de crédito, se envía el correo con los documentos
    # Customer documents: mailed once, on the check that turns them 'aceptado' from any other state (as the cron
    # does), and only to a customer with an e-mail address.
    if inv.move_type in ['out_invoice', 'out_refund']:
        first_acceptance = last_state != 'aceptado' and bool(inv.partner_id.email)
    else:
        first_acceptance = not last_state or last_state == 'procesando'
    if inv.tipo_documento != 'FEC' and estado_m_h == 'aceptado' and first_acceptance:
        # if not inv.partner_id.opt_out:
        if inv.move_type in ['in_invoice', 'in_refund']:
            email_template = self.env.ref('cr_electronic_invoice.email_template_invoice_vendor', False)
        else:
            # The template the database uses for this document (invoice or credit note, or a localization's own)
            email_template = inv._get_mail_template()

        attachments = get_invoice_attachments(inv, inv.id)

        if len(attachments) == 2:
            # The XMLs go with this e-mail only: the template is shared, so it is left untouched
            try:
                email_template.with_context(type='binary', default_type='binary').send_mail(
                    inv.id, raise_exception=False, force_send=True,
                    email_values={'attachment_ids': [(4, attachment) for attachment in attachments]})
            except Exception:
                _logger.exception('FECR - consulta documento error al enviar correo: %s', inv.number_electronic)


def send_message(inv, date_cr, xml, token, env):
    endpoint = fe_enums.UrlHaciendaRecepcion[env]

    vat = clean_identification(inv.partner_id.vat, inv.partner_id.identification_id.code)
    xml_base64 = string_to_base64(xml)

    comprobante = {'clave': inv.number_electronic,
                   'consecutivoReceptor': inv.consecutive_number_receiver,
                   "fecha": date_cr,
                   'emisor': {'tipoIdentificacion': str(inv.partner_id.identification_id.code),
                              'numeroIdentificacion': vat
                              },
                   'receptor': {'tipoIdentificacion': str(inv.company_id.identification_id.code),
                                'numeroIdentificacion': inv.company_id.vat},
                   'comprobanteXml': xml_base64}

    headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer {}'.format(token)}
    try:
        response = requests.post(endpoint, data=json.dumps(comprobante), headers=headers,
                                 timeout=HACIENDA_TIMEOUT)

    except requests.exceptions.RequestException as e:
        _logger.info('Exception %s', e)
        return {'status': 400, 'text': 'Excepción de envio XML'}
        # raise Exception(e)

    if (200 <= response.status_code <= 299):
        return {'status': response.status_code, 'text': response.text}

    _logger.error('E-INV CR - ERROR SEND MESSAGE - RESPONSE:%s', response.headers.get('X-Error-Cause', 'Unknown'))
    return {'status': response.status_code, 'text': response.headers.get('X-Error-Cause', 'Unknown')}


def load_xml_data(invoice, load_lines, account_id, product_id=False, analytic_account_id=False):
    try:
        invoice_xml = etree.fromstring(
            base64.b64decode(invoice.xml_supplier_approval))
        doc_types = 'FacturaElectronica|NotaCreditoElectronica|NotaDebitoElectronica|TiqueteElectronico'
        document_type = re.search(doc_types, invoice_xml.tag).group(0)

        if document_type == 'TiqueteElectronico':
            raise UserError(
                _("This is a TICKET only invoices are valid for taxes"))

    except Exception as e:
        raise UserError(_("This XML file is not XML-compliant. Error: %s") % e)

    namespaces = invoice_xml.nsmap
    inv_xmlns = namespaces.pop(None)
    namespaces['inv'] = inv_xmlns

    # invoice.consecutive_number_receiver = invoice_xml.xpath("inv:NumeroConsecutivo", namespaces=namespaces)[0].text
    invoice.ref = invoice_xml.xpath(
        "inv:NumeroConsecutivo", namespaces=namespaces)[0].text

    invoice.number_electronic = invoice_xml.xpath(
        "inv:Clave", namespaces=namespaces)[0].text
    activity_node = invoice_xml.xpath(
        "inv:CodigoActividad", namespaces=namespaces)
    activity_id = False
    activity = False
    if activity_node:
        activity = invoice.env['economic.activity'].with_context(active_test=False).search([('code',
                                                                                             '=',
                                                                                             activity_node[0].text)],
                                                                                           limit=1)
        activity_id = activity.id

    invoice.date_issuance = invoice_xml.xpath(
        "inv:FechaEmision", namespaces=namespaces)[0].text
    invoice.invoice_date = invoice.date_issuance
    invoice.tipo_documento = False

    emisor = invoice_xml.xpath(
        "inv:Emisor/inv:Identificacion/inv:Numero", namespaces=namespaces)[0].text
    tipo_emisor = invoice_xml.xpath(
        "inv:Emisor/inv:Identificacion/inv:Tipo", namespaces=namespaces)[0].text
    nombre_emisor = invoice_xml.xpath(
        "inv:Emisor/inv:Nombre", namespaces=namespaces)[0].text
    pais_emisor = invoice.env['res.country'].search(
        [('name', '=', 'Costa Rica')], limit=1).id

    try:
        telefono_emisor = invoice_xml.xpath(
            "inv:Emisor/inv:Telefono/inv:NumTelefono", namespaces=namespaces)[0].text
    except IndexError:
        telefono_emisor = ''
    try:
        otrassenas_emisor = invoice_xml.xpath(
            "inv:Emisor/inv:Telefono/inv:NumTelefono", namespaces=namespaces)[0].text
    except IndexError:
        otrassenas_emisor = ''

    correo_emisor = invoice_xml.xpath(
        "inv:Emisor/inv:CorreoElectronico", namespaces=namespaces)[0].text

    receptor_node = invoice_xml.xpath(
        "inv:Receptor/inv:Identificacion/inv:Numero", namespaces=namespaces)
    if receptor_node:
        receptor = receptor_node[0].text
    else:
        raise UserError(_('El receptor no está definido en el xml'))

    if receptor != invoice.company_id.vat:
        raise UserError(_('El receptor no corresponde con la compañía actual con identificación ' +
                          receptor + '. Por favor active la compañía correcta.'))

    currency_node = invoice_xml.xpath("inv:ResumenFactura/inv:CodigoTipoMoneda/inv:CodigoMoneda",
                                      namespaces=namespaces)
    if currency_node:
        invoice.currency_id = invoice.env['res.currency'].search(
            [('name', '=', currency_node[0].text)], limit=1).id
    else:
        invoice.currency_id = invoice.env['res.currency'].search(
            [('name', '=', 'CRC')], limit=1).id

    partner = invoice.env['res.partner'].search([('vat', '=', emisor), '|',
                                                 ('company_id', '=',
                                                  invoice.company_id.id),
                                                 ('company_id', '=', False)], limit=1)

    if partner:
        invoice.partner_id = partner
    else:
        new_partner = invoice.env['res.partner'].create({'name': nombre_emisor,
                                                         'vat': emisor,
                                                         'identification_id': tipo_emisor,
                                                         'type': 'contact',
                                                         'country_id': pais_emisor,
                                                         'phone': telefono_emisor,
                                                         'email': correo_emisor,
                                                         'street': otrassenas_emisor,
                                                         'supplier_rank': 1})
        if new_partner:
            invoice.partner_id = new_partner
        else:
            raise UserError(_('The provider in the invoice does not exists. ' +
                              'I tried to created without success. Please review it.'))

    # after the supplier, which brings its own activity: the one the document states wins
    if activity:
        invoice.economic_activity_id = activity
    # invoice.account_id = partner.property_account_payable_id
    invoice.invoice_payment_term_id = partner.property_supplier_payment_term_id

    payment_method_node = invoice_xml.xpath(
        "inv:MedioPago", namespaces=namespaces)
    if payment_method_node:
        invoice.payment_methods_id = invoice.env['payment.methods'].search([('sequence',
                                                                             '=',
                                                                             payment_method_node[0].text)], limit=1)
    else:
        invoice.payment_methods_id = partner.payment_methods_id

    _logger.debug('FECR - load_lines: %s - account: %s', load_lines, account_id)


    product = False
    if product_id:
        product = product_id

    analytic_account = False
    if analytic_account_id:
        analytic_account = analytic_account_id.id

    # if load_lines and not invoice.invoice_line_ids:
    count_products = 0
    if load_lines:
        lines = invoice_xml.xpath(
            "inv:DetalleServicio/inv:LineaDetalle", namespaces=namespaces)
        new_lines = []
        for line in lines:
            product_uom = invoice.env['uom.uom'].search([('code', '=', line.xpath("inv:UnidadMedida", namespaces=namespaces)[0].text)], limit=1)
            if product_id:
                if product_id.uom_id.id != product_uom.id:
                    product_uom = product_id.uom_id
                    
            total_amount = float(line.xpath(
                "inv:MontoTotal", namespaces=namespaces)[0].text)

            code = line.xpath("inv:Codigo", namespaces=namespaces)[0].text if line.xpath("inv:Codigo", namespaces=namespaces) else line.xpath("inv:CodigoCABYS", namespaces=namespaces)[0].text
            name = line.xpath("inv:Detalle", namespaces=namespaces)[0].text
            
            product_id, analytic_account, account = invoice.env['process.invoices'].assign_product_data(partner, code, name)
            if partner.save_products:
                count_products = invoice.env['process.invoices'].save_partner_product(partner, code, name, count_products)
            
            discount_percentage = 0.0
            discount_note = None
            discount_code = False
            other_discount_code = False

            if total_amount > 0:
                discount_node = line.xpath("inv:Descuento", namespaces=namespaces)
                if discount_node:
                    # a line may carry several discounts: their sum, with the code of the first
                    discount_amount = sum(
                        float(node.xpath("inv:MontoDescuento", namespaces=namespaces)[0].text or "0.0")
                        for node in discount_node)
                    discount_percentage = discount_amount / total_amount * 100
                    if discount_node[0].xpath("inv:NaturalezaDescuento", namespaces=namespaces):
                        discount_note = discount_node[0].xpath("inv:NaturalezaDescuento", namespaces=namespaces)[0].text
                    discount_code = discount_node[0].xpath("inv:CodigoDescuento", namespaces=namespaces)
                else:
                    discount_amount_node = line.xpath("inv:MontoDescuento", namespaces=namespaces)
                    discount_code = line.xpath("inv:CodigoDescuento", namespaces=namespaces)
                    if discount_amount_node:
                        discount_amount = float(discount_amount_node[0].text or "0.0")
                        discount_percentage = discount_amount / total_amount * 100
                        if discount_node[0].xpath("inv:NaturalezaDescuento", namespaces=namespaces):
                            discount_note = line.xpath("inv:NaturalezaDescuento", namespaces=namespaces)[0].text
                        discount_code = discount_node[0].xpath("inv:CodigoDescuento", namespaces=namespaces)
                if discount_code:
                    discount_code = invoice.env["discount.code"].search([("code", "=", discount_code[0].text)], limit=1)
                    if discount_code.code == "99":
                        other_discount_code = discount_node[0].xpath("inv:CodigoDescuentoOTRO", namespaces=namespaces)
                        if other_discount_code:
                            other_discount_code = other_discount_code[0].text

            total_tax = 0.0
            taxes = []
            tax_nodes = line.xpath("inv:Impuesto", namespaces=namespaces)
            for tax_node in tax_nodes:
                tax_code = re.sub(
                    r"[^0-9]+", "", tax_node.xpath("inv:Codigo", namespaces=namespaces)[0].text)
                tax_amount = float(tax_node.xpath(
                    "inv:Tarifa", namespaces=namespaces)[0].text)
                _logger.debug('FECR - tax_code: %s', tax_code)
                _logger.debug('FECR - tax_amount: %s', tax_amount)

                if product_id and product_id.non_tax_deductible:
                    tax = invoice.env['account.tax'].search([('tax_code', '=', tax_code),
                                                             ('amount', '=',
                                                              tax_amount),
                                                             ('type_tax_use',
                                                              '=', 'purchase'),
                                                             ('non_tax_deductible',
                                                              '=', True),
                                                             ('active', '=', True)], limit=1)
                else:
                    tax = invoice.env['account.tax'].search([('tax_code', '=', tax_code),
                                                             ('amount', '=',
                                                              tax_amount),
                                                             ('type_tax_use',
                                                              '=', 'purchase'),
                                                             ('non_tax_deductible',
                                                              '=', False),
                                                             ('active', '=', True)], limit=1)

                if tax:
                    total_tax += float(tax_node.xpath("inv:Monto",
                                       namespaces=namespaces)[0].text)

                    exonerations = tax_node.xpath(
                        "inv:Exoneracion", namespaces=namespaces)
                    if exonerations:
                        for exoneration_node in exonerations:
                            exoneration_percentage = float(exoneration_node.xpath("inv:TarifaExonerada",namespaces=namespaces)[0].text) if exoneration_node.xpath("inv:TarifaExonerada",namespaces=namespaces) else float(exoneration_node.xpath("inv:PorcentajeExoneracion",namespaces=namespaces)[0].text)
                            tax = invoice.env['account.tax'].search([('percentage_exoneration',
                                                                      '=',
                                                                      exoneration_percentage),
                                                                     ('type_tax_use',
                                                                      '=', 'purchase'),
                                                                     ('non_tax_deductible',
                                                                      '=', False),
                                                                     ('has_exoneration',
                                                                      '=', True),
                                                                     ('active', '=', True)], limit=1)
                            taxes.append((4, tax.id))
                    else:
                        taxes.append((4, tax.id))

                else:
                    if product_id and product_id.non_tax_deductible:
                        raise UserError(_(str('Tax code %s and percentage %s as non-tax ', (tax_code, tax_amount)) +
                                          'deductible is not registered in the system'))
                    raise UserError(_(str('Tax code %s and percentage %s is not ' % (tax_code, tax_amount)) +
                                      'registered in the system'))

            _logger.debug('E-INV CR - impuestos de linea: %s', (taxes))
            columns = {'name': line.xpath("inv:Detalle", namespaces=namespaces)[0].text,
                        'move_id': invoice.id,
                        'price_unit': line.xpath("inv:PrecioUnitario", namespaces=namespaces)[0].text,
                        'quantity': line.xpath("inv:Cantidad", namespaces=namespaces)[0].text,
                        'product_uom_id': product_uom.id,
                        'sequence': line.xpath("inv:NumeroLinea", namespaces=namespaces)[0].text,
                        'discount': discount_percentage,
                        'discount_note': discount_note,
                        'discount_code_id': discount_code.id if discount_code else False,
                        'other_discount_code': other_discount_code if other_discount_code else False,
                        'product_id': product_id.id,
                        'account_id': account.id,
                #       'analytic_account_id': analytic_account,
                        'economic_activity_id': activity_id,
                        'tax_ids': taxes}
            new_lines.append((0, 0, columns))

        if new_lines:
            invoice.invoice_line_ids = [(5, 0, 0)]
            
            account_temp = partner.property_account_payable_id
            final_account = partner.property_account_payable_id
            if (not partner.property_account_payable_id.currency_id and invoice.currency_id.name == 'USD') or \
                (partner.property_account_payable_id.currency_id and partner.property_account_payable_id.currency_id.id != invoice.currency_id.id):
                for account in partner.partner_payable_accounts:
                    if (not account.account_id.currency_id.id and invoice.currency_id.name == 'CRC') or \
                       (account.account_id.currency_id.id == invoice.currency_id.id):
                        final_account = account.account_id
                        break
                if not final_account or final_account == partner.property_account_payable_id:
                    if invoice.currency_id.name == 'USD':
                        final_account = invoice.env['account.account'].search([('code', '=', '20-01-01-02-01')], limit=1)
                    else:
                        final_account = invoice.env['account.account'].search([('code', '=', '20-01-01-02-03')], limit=1)
            
            # Use context to avoid secondary currency validation when creating the lines
            # This prevents errors when the account has a secondary currency different from the invoice
            partner.property_account_payable_id = final_account
            # Use check_move_validity=False to avoid secondary currency validation
            # and skip_account_move_synchronization=True to prevent automatic synchronization
            invoice.with_context(check_move_validity=False, skip_account_move_synchronization=True).invoice_line_ids = new_lines
            # Synchronize the journal entry lines after creating them to ensure they have the correct account and currency
            invoice._sync_dynamic_lines({'records': invoice})
            partner.property_account_payable_id = account_temp

    invoice.amount_total_electronic_invoice = invoice_xml.xpath("inv:ResumenFactura/inv:TotalComprobante",
                                                                namespaces=namespaces)[0].text

    tax_node = invoice_xml.xpath(
        "inv:ResumenFactura/inv:TotalImpuesto", namespaces=namespaces)
    if tax_node:
        invoice.amount_tax_electronic_invoice = tax_node[0].text
    invoice._compute_amount()


def load_p12(p12file, password):
    """Private key and certificate of the company's cryptographic key (.p12).

    A PIN that does not open the file (typically the production PIN left with a test key,
    or the reverse) used to surface as a bare "Invalid password or PKCS12 data" traceback.
    """
    _password = password.encode() if isinstance(password, str) else password
    try:
        private_key, certificate, _chain = crypto_pkcs12.load_key_and_certificates(
            base64.b64decode(p12file), _password
        )
        if private_key is None or certificate is None:
            raise ValueError('the file has no key or no certificate')
    except ValueError:
        raise UserError(_(
            'No se pudo abrir la llave criptográfica de la compañía: el PIN no corresponde al '
            'archivo .p12, o el archivo no es una llave válida. Revise el PIN y la llave en la '
            'configuración de factura electrónica de la compañía; ambos deben ser del mismo '
            'ambiente (pruebas o producción).')) from None
    return private_key, certificate


def p12_expiration_date(p12file, password):
    _key, cert = load_p12(p12file, password)
    return cert.not_valid_after
