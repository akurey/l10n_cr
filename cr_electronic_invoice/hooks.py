TERM = "Search a name or Tax ID..."
TRANSLATION = "Buscar nombre o cédula..."


def set_partner_placeholder(env):
    """The partner placeholder of the invoice form says «cédula» in Spanish (Costa Rica). Odoo's own Spanish for Latin
    America (loaded by `account`) says «RFC» (Mexico), and loading a module's .po never overwrites a translation that
    exists, so it is written here: on installation (post_init_hook) and on update (migration)."""
    view = env.ref('account.view_move_form', raise_if_not_found=False)
    if view and 'es_CR' in {code for code, _name in env['res.lang'].get_installed()}:
        view.update_field_translations('arch_db', {'es_CR': {TERM: TRANSLATION}})


def post_init_hook(env):
    set_partner_placeholder(env)
