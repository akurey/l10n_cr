from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCrContacts(TransactionCase):

    def test_the_code_typed_without_the_plus(self):
        Partner = self.env['res.partner']
        self.assertEqual(Partner._phone_split('50688888888'), ('506', '88888888'))
        self.assertEqual(Partner._phone_split('+50688888888'), ('506', '88888888'))
        self.assertEqual(Partner._phone_split('0050688888888'), ('506', '88888888'))

    def test_display_address_drops_empty_separators(self):
        partner = self.env['res.partner'].create({
            'name': "Address Test", 'city': "Escazú", 'country_id': self.env.ref('base.cr').id})
        address = partner._display_address()
        self.assertNotIn('- /', address)
        self.assertFalse(address.rstrip().endswith(('-', '/')))

    def test_new_contacts_are_spanish_and_a_language_given_is_kept(self):
        self.env['res.lang']._activate_lang('es_CR')
        self.env['res.lang']._activate_lang('en_GB')
        self.env['ir.default'].set('res.partner', 'lang', 'en_US')
        Partner = self.env['res.partner']
        self.assertTrue(Partner._cr_spanish_default_lang())
        self.assertFalse(Partner._cr_spanish_default_lang(), "only once: it is no longer en_US")
        english = self.env(context=dict(self.env.context, lang='en_US'))['res.partner']
        self.assertEqual(english.create({'name': "QA idioma"}).lang, 'es_CR')
        self.assertEqual(english.create({'name': "QA en", 'lang': 'en_GB'}).lang, 'en_GB')

    def test_another_saved_default_is_left_alone(self):
        self.env['ir.default'].set('res.partner', 'lang', 'en_GB')
        self.assertFalse(self.env['res.partner']._cr_spanish_default_lang())
        self.assertEqual(self.env['ir.default']._get('res.partner', 'lang'), 'en_GB')
