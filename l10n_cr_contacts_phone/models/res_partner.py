import logging
import re

from odoo import api, models

_logger = logging.getLogger(__name__)


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def _display_address(self, without_company=False):
        """Costa Rica's format is «city - province / postal code»: without a province or a code the separators stayed
        («Escazú - /»). A line loses the separators that have nothing next to them."""
        lines = super()._display_address(without_company=without_company).split('\n')
        lines = [re.sub(r'-\s*/', '-', line) for line in lines]
        return '\n'.join(re.sub(r'(\s+[-/])+\s*$|^\s*([-/]\s+)+', '', line) for line in lines)

    @api.model
    def _phone_split(self, phone, default_region=None):
        """Adds the Costa Rican shortcut: the code typed without the + (``50688888888``)."""
        phone = (phone or '').strip()
        digits = re.sub(r'\D', '', phone)
        if not phone.startswith(('+', '00')) and len(digits) == 11 and digits.startswith('506'):
            return '506', digits[3:]
        return super()._phone_split(phone, default_region=default_region)

    @api.model
    def _cr_spanish_default_lang(self):
        """New contacts in Costa Rican Spanish. The saved default language of a new contact is en_US in a fresh
        database, and the website offers es_CR. Only that default changes, and only when it is en_US: a language given
        on purpose is kept. Returns whether it changed."""
        Default = self.env['ir.default'].sudo()
        current = Default._get('res.partner', 'lang')
        if current != 'en_US' or not self.env['res.lang']._lang_get('es_CR').active:
            if current != 'es_CR':
                _logger.warning("New contacts keep the saved default language %r (not changed to es_CR: it was not "
                                "en_US, or es_CR is not active)", current)
            return False
        Default.set('res.partner', 'lang', 'es_CR')
        return True
