{
    'name': 'Costa Rica eCommerce Electronic Invoice',
    'version': '19.0.1.5.0',
    'summary': 'Customers ask for an electronic invoice in their name at checkout; otherwise an electronic ticket',
    'category': 'Website/Website',
    'author': 'Akurey',
    'website': 'https://github.com/akurey/l10n_cr',
    'license': 'LGPL-3',
    'depends': ['website_sale', 'cr_electronic_invoice'],
    'data': [
        'security/ir.model.access.csv',
        'views/order_einvoice_views.xml',
        'views/einvoice_templates.xml',
        'views/res_config_settings_views.xml',
        'views/sale_order_views.xml',
    ],
    'assets': {
        'web.assets_frontend': [
            'cr_website_sale_einvoice/static/src/scss/einvoice.scss',
            'cr_website_sale_einvoice/static/src/interactions/einvoice_toggle.js',
            'cr_website_sale_einvoice/static/src/interactions/einvoice_lookup.js',
        ],
    },
    'installable': True,
}
