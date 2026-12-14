{
    'name': 'Facturación electrónica Costa Rica: Punto de Venta',
    'version': '19.0.1.5.1',
    'author': 'Odoo CR',
    'license': 'AGPL-3',
    'website': 'https://github.com/odoocr',
    'category': 'Accounting/Localizations/Point of Sale',
    'summary': 'The invoices of the standard point of sale are electronic documents for Hacienda',
    'depends': ['point_of_sale', 'cr_electronic_invoice'],
    'data': [
        'security/ir.model.access.csv',
        'data/res_partner_data.xml',
        'data/payment_term_data.xml',
        'views/pos_order_views.xml',
        'views/pos_payment_method_views.xml',
        'views/res_partner_views.xml',
    ],
    'assets': {
        'point_of_sale._assets_pos': ['cr_pos_einvoice/static/src/**/*'],
        'web.assets_tests': ['cr_pos_einvoice/static/tests/tours/**/*'],
    },
}
