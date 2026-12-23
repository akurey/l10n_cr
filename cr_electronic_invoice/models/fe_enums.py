UrlHaciendaToken = {
    'api-stag': 'https://idp.comprobanteselectronicos.go.cr/auth/realms/rut-stag/protocol/openid-connect/token',
    'api-prod': 'https://idp.comprobanteselectronicos.go.cr/auth/realms/rut/protocol/openid-connect/token',
}

UrlHaciendaRecepcion = {
    'api-stag': 'https://api-sandbox.comprobanteselectronicos.go.cr/recepcion/v1/recepcion/',
    'api-prod': 'https://api.comprobanteselectronicos.go.cr/recepcion/v1/recepcion/',
}

# Documents Hacienda received from an issuer (GET, paged with offset/limit)
UrlHaciendaComprobantes = {
    'api-stag': 'https://api-sandbox.comprobanteselectronicos.go.cr/recepcion/v1/comprobantes',
    'api-prod': 'https://api.comprobanteselectronicos.go.cr/recepcion/v1/comprobantes',
}

TipoCedula = {   # no se está usando !!
    'Fisico': 'fisico',
    'Juridico': 'juridico',
    'Dimex': 'dimex',
    'Nite': 'nite',
    'Extranjero': 'extranjero',
}

SituacionComprobante = {
    'normal': '1',
    'contingencia': '2',
    'sininternet': '3',
}

TipoDocumento = {
    'FE': '01',  # Factura Electrónica
    'ND': '02',  # Nota de Débito
    'NC': '03',  # Nota de Crédito
    'TE': '04',  # Tiquete Electrónico
    'CCE': '05',  # confirmacion comprobante electronico
    'CPCE': '06',  # confirmacion parcial comprobante electronico
    'RCE': '07',  # rechazo comprobante electronico
    'FEC': '08',  # Factura Electrónica de Compra
    'FEE': '09',  # Factura Electrónica de Exportación
    'REP': '10',  # Recibo Electrónico de Pago
}

# Xmlns used by Hacienda
XmlnsHacienda = {
    'FE': 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/facturaElectronica',
    'ND': 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/notaDebitoElectronica',
    'NC': 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/notaCreditoElectronica',
    'TE': 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/tiqueteElectronico',
    'FEC': 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/facturaElectronicaCompra',
    'FEE': 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/facturaElectronicaExportacion',
    'REP': 'https://cdn.comprobanteselectronicos.go.cr/xml-schemas/v4.4/reciboElectronicoPago'
}

schemaLocation = {
    'FE': 'https://www.hacienda.go.cr/ATV/Comprobante' +
    'Electronico/docs/esquemas/2016/v4.4/FacturaElectronica_V4.4.xsd',
    'ND': 'https://www.hacienda.go.cr/ATV/Comprobante' +
    'Electronico/docs/esquemas/2016/v4.4/NotaDebitoElectronica_V4.4.xsd',
    'NC': 'https://www.hacienda.go.cr/ATV/Comprobante' +
    'Electronico/docs/esquemas/2016/v4.4/NotaCreditoElectronica_V4.4.xsd',
    'TE': 'https://www.hacienda.go.cr/ATV/Comprobante' +
    'Electronico/docs/esquemas/2016/v4.4/TiqueteElectronico_V4.4.xsd',
    'FEC': 'https://www.hacienda.go.cr/ATV/Comprobante' +
    'Electronico/docs/esquemas/2016/v4.4/FacturaElectronicaCompra_V4.4.xsd',
    'FEE': 'https://www.hacienda.go.cr/ATV/Comprobante' +
    'Electronico/docs/esquemas/2016/v4.4/FacturaElectronicaExportacion_V4.4.xsd',
    'REP': 'https://www.hacienda.go.cr/ATV/Comprobante' +
    'Electronico/docs/esquemas/2024/v4.4/ReciboElectronicoPago_V4.4.xsd',
}

tagName = {
    'FE': 'FacturaElectronica',  # Factura Electrónica
    'ND': 'NotaDebitoElectronica',  # Nota de Débito
    'NC': 'NotaCreditoElectronica',  # Nota de Crédito
    'TE': 'TiqueteElectronico',  # Tiquete Electrónico
    'FEC': 'FacturaElectronicaCompra',  # Factura Electrónica de Compra
    'FEE': 'FacturaElectronicaExportacion',  # Factura Electrónica de Exportación
    'REP': 'ReciboElectronicoPago'  # Recibo Electrónico de Pago
}

# Line transaction type (TipoTransaccion, v4.4): the codes of the official list.
TRANSACTION_TYPES = [
    ('01', 'Regular sale of goods and services'),
    ('02', 'Own use of goods, exempt'),
    ('03', 'Own use of goods, taxed'),
    ('04', 'Own use of services, exempt'),
    ('05', 'Own use of services, taxed'),
    ('06', 'Membership fee'),
    ('07', 'Membership fee, exempt'),
    ('08', 'Capital goods for the issuer'),
    ('09', 'Capital goods for the receiver'),
    ('10', 'Capital goods for the issuer and the receiver'),
    ('11', 'Capital goods for own use, exempt, for the issuer'),
    ('12', 'Capital goods given for no consideration to third parties, exempt, for the issuer'),
    ('13', 'No consideration to third parties'),
]

# The schemas that take <TipoTransaccion> in a line (the electronic ticket's does not).
TRANSACTION_TYPE_DOCUMENTS = ('FE', 'ND', 'NC', 'FEC', 'FEE')
