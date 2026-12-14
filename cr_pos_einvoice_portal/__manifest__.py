{
    'name': 'Costa Rica Point of Sale Invoice Request',
    'version': '19.0.1.0.0',
    'summary': 'The link on the receipt turns an electronic ticket into an electronic invoice',
    'category': 'Accounting/Localizations/Point of Sale',
    'author': 'Akurey',
    'website': 'https://github.com/akurey/l10n_cr',
    'license': 'AGPL-3',
    'depends': ['cr_pos_einvoice', 'cr_website_sale_einvoice'],
    'data': [
        'views/pos_ticket_templates.xml',
    ],
    'installable': True,
}
