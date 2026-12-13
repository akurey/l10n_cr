{
    'name': 'Facturación electrónica Costa Rica: Punto de Venta',
    'version': '19.0.1.2.0',
    'author': 'Odoo CR',
    'license': 'AGPL-3',
    'website': 'https://github.com/odoocr',
    'category': 'Accounting/Localizations/Point of Sale',
    'summary': 'The invoices of the standard point of sale are electronic documents for Hacienda',
    'depends': ['point_of_sale', 'cr_electronic_invoice'],
    # both give a consecutive to a sale of the point of sale
    'excludes': ['cr_electronic_invoice_pos'],
    'data': [
        'security/ir.model.access.csv',
        'data/res_partner_data.xml',
        'views/pos_order_views.xml',
        'views/pos_payment_method_views.xml',
        'views/res_partner_views.xml',
    ],
}
