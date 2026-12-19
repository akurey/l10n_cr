{
    'name': 'Costa Rica - Contact phones and addresses',
    'version': '19.0.1.0.0',
    'summary': 'Costa Rica layer over contacts_phone: +506 shortcut, address separators, Spanish default language',
    'category': 'Contacts',
    'author': 'Akurey',
    'license': 'LGPL-3',
    'depends': ['contacts_phone'],
    'data': [],
    'assets': {
        'web.assets_frontend': ['l10n_cr_contacts_phone/static/src/phones/*.js'],
        'point_of_sale._assets_pos': ['l10n_cr_contacts_phone/static/src/phones/*.js'],
    },
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
}
