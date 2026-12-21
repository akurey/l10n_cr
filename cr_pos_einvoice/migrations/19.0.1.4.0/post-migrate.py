from odoo import SUPERUSER_ID, api

OLD_NAMES = ('30 days (point of sale on account)', '30 días (venta a cuenta en el punto de venta)')


def migrate(cr, version):
    """The default term of a sale on account goes from 30 to 8 days. It is noupdate data: only a term still as it
    was shipped is changed.

    Needed only by databases that installed the module before 19.0.1.4.0: a new installation gets the term of 8 days
    from its data."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    term = env.ref('cr_pos_einvoice.payment_term_on_account', raise_if_not_found=False)
    if not term or term.with_context(lang='en_US').name != OLD_NAMES[0]:
        return
    line = term.line_ids
    if len(line) != 1 or (line.value, line.value_amount, line.delay_type, line.nb_days) != (
            'percent', 100.0, 'days_after', 30):
        return
    line.nb_days = 8
    # a name someone translated their own way stays
    names = {'en_US': "8 days (point of sale on account)"}
    for code, _name in env['res.lang'].get_installed():
        if code.startswith('es') and term.with_context(lang=code).name in OLD_NAMES:
            names[code] = "8 días (venta a cuenta en el punto de venta)"
    term.update_field_translations('name', names)
