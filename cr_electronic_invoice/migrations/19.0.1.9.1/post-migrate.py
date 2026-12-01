from odoo import SUPERUSER_ID, api

TERM = "Search a name or Tax ID..."
TRANSLATION = "Buscar nombre o cédula..."


def migrate(cr, version):
    """The partner placeholder of the invoice form says «cédula» in Spanish (Costa Rica). Odoo's own Spanish for Latin
    America says «RFC» (Mexico) and an update does not overwrite a translation that exists, so it is written here."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    view = env.ref('account.view_move_form', raise_if_not_found=False)
    if not view:
        return
    installed = {code for code, _name in env['res.lang'].get_installed()}
    for lang in ('es_CR', 'es'):
        if lang in installed:
            view.update_field_translations('arch_db', {lang: {TERM: TRANSLATION}})
