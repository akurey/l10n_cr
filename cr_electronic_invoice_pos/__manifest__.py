{
    'name': 'Facturación electrónica Costa Rica POS',
    'version': '19.0.1.0.10',
    'author': 'TechMicro Inc S.A., Odoo CR',
    'license': 'OPL-1',
    'website': 'http://www.techmicrocr.com',
    'category': 'Account',
    'depends': [
        'cr_electronic_invoice',
        'point_of_sale',
    ],
    'data': [
        'views/electronic_invoice_views.xml',
        'data/data.xml',
        'data/mail_activity_data.xml',
        'data/payment_methods_data.xml',
        'views/pos_payment_method.xml',
    ],
    'assets': {
        'point_of_sale._assets_pos': [
            'cr_electronic_invoice_pos/static/src/js/models.js',
            'cr_electronic_invoice_pos/static/src/xml/pos.xml',
        ],
    },
    'installable': True,
}
