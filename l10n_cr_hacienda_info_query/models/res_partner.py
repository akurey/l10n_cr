import re

from odoo import api, fields, models
from datetime import datetime
import json
import requests


class ResPartner(models.Model):
    _inherit = 'res.partner'

    hacienda_query_warning = fields.Text(string="Hacienda Query Warning", store=False)

    def limpiar_cedula(self, vat):
        if vat:
            # New cédulas jurídicas have an alphanumeric consecutive (3-101-A00001): only
            # that shape keeps its letters; anything else keeps its digits, as before.
            alphanumeric = ''.join(i for i in vat if i.isalnum()).upper()
            if re.fullmatch(r'\d{4}[A-Z0-9]{6}', alphanumeric):
                return alphanumeric
            return ''.join(i for i in vat if i.isdigit())

    def definir_informacion(self, cedula):
        errors = []
        set_param = self.env['ir.config_parameter'].sudo().set_param
        get_param = self.env['ir.config_parameter'].sudo().get_param

        url_base_yo_contribuyo = get_param('url_base_yo_contribuyo')
        usuario_yo_contribuyo = get_param('usuario_yo_contribuyo')
        token_yo_contribuyo = get_param('token_yo_contribuyo')
        url_base = get_param('url_base')

        if url_base_yo_contribuyo and usuario_yo_contribuyo and token_yo_contribuyo:
            url_base_yo_contribuyo = url_base_yo_contribuyo.strip()

            if url_base_yo_contribuyo[-1:] == '/':
                url_base_yo_contribuyo = url_base_yo_contribuyo[:-1]

            end_point = url_base_yo_contribuyo + 'identificacion=' + cedula

            headers = {'access-user': usuario_yo_contribuyo, 'access-token': token_yo_contribuyo}

            try:
                peticion = requests.get(end_point, headers=headers, timeout=10)
                all_emails_yo_contribuyo = ''

                if peticion.status_code in (200, 202) and len(peticion._content) > 0:
                    contenido = json.loads(str(peticion._content, 'utf-8'))
                    emails_yo_contribuyo = contenido['Resultado']['Correos']
                    for email_yo_contribuyo in emails_yo_contribuyo:
                        all_emails_yo_contribuyo = all_emails_yo_contribuyo + email_yo_contribuyo['Correo'] + ','
                    all_emails_yo_contribuyo = all_emails_yo_contribuyo[:-1]
                    self.email = all_emails_yo_contribuyo
            except Exception:
                errors.append(self.env._(
                    'Could not get the email from Hacienda (Yo Contribuyo): '
                    'the service is unavailable at this moment.'))

        if url_base:
            url_base = url_base.strip()

            if url_base[-1:] == '/':
                url_base = url_base[:-1]

            end_point = url_base + 'identificacion=' + cedula

            headers = {'content-type': 'application/json', }

            try:
                peticion = requests.get(end_point, headers=headers, timeout=10)

                ultimo_mensaje = 'Fecha/Hora: ' + str(datetime.now()) + \
                                 ', Codigo: ' + str(peticion.status_code) + \
                                 ', Mensaje: ' + str(peticion._content.decode())
                set_param('ultima_respuesta', ultimo_mensaje)
                if peticion.status_code in (200, 202) and len(peticion._content) > 0:
                    contenido = json.loads(str(peticion._content, 'utf-8'))

                    if contenido.get('nombre') and contenido.get('tipoIdentificacion'):
                        self.name = contenido.get('nombre')
                        if 'identification_id' in self._fields:
                            clasificacion = contenido.get('tipoIdentificacion')

                            self.identification_id = self.env['identification.type'].search([('code',
                                                                                          '=',
                                                                                          clasificacion)], limit=1).id

                    if contenido.get('actividades') and 'activity_id' in self._fields:
                        for act in contenido.get('actividades'):
                            if act.get('estado') == 'A':
                                self.activity_id = self.env['economic.activity'].search([('code',
                                                                                      '=',
                                                                                      str(act.get('codigo')))],
                                                                                    limit=1).id
            except Exception:
                errors.append(self.env._(
                    'Could not get the name from Hacienda: the service is unavailable at this moment.'))
        return errors

    @api.onchange('vat')
    def onchange_vat(self):
        company = self.env.company
        if (self.env.context.get('cr_pos_lookup')
                and getattr(company, '_cr_pos_issues_electronic_documents', None)
                and company._cr_pos_issues_electronic_documents()):
            # the till of cr_pos_einvoice does its own lookup
            return
        errors = self.definir_informacion(self.vat) if self.vat else []
        self.hacienda_query_warning = '\n'.join(errors) or False
