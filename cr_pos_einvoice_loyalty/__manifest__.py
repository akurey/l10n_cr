{
    'name': 'Facturación electrónica Costa Rica: Punto de Venta y lealtad',
    'version': '19.0.1.0.0',
    'author': 'Odoo CR',
    'license': 'AGPL-3',
    'website': 'https://github.com/odoocr',
    'category': 'Accounting/Localizations/Point of Sale',
    'summary': 'The discount of a loyalty program reaches the electronic document with its Hacienda discount code',
    'depends': ['cr_pos_einvoice', 'pos_loyalty'],
    'data': ['views/loyalty_program_views.xml'],
    'auto_install': True,
}
