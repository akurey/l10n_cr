import os
import re

from lxml import etree

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import api_facturae, fe_enums

XSD_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'xsd-4.4')


@tagged('post_install', '-at_install')
class TestTransactionType(TransactionCase):
    """TipoTransaccion of each line (v4.4): the list, the XML and the price of own use of goods."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.customer = cls.env['res.partner'].create({'name': 'Cliente de prueba', 'email': 'cliente@example.com'})
        cls.product = cls.env['product.product'].create({
            'name': 'Vino de prueba', 'list_price': 10000.0, 'standard_price': 4000.0, 'type': 'consu'})

    def _invoice(self, transaction_type=None):
        line = {'product_id': self.product.id, 'quantity': 2}
        if transaction_type:
            line['transaction_type'] = transaction_type
        return self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.customer.id, 'invoice_line_ids': [(0, 0, line)]})

    def test_the_list_is_the_one_of_the_schema(self):
        """Our selection has the 13 codes of TipoTransaccionType, no more and no fewer."""
        tree = etree.parse(os.path.join(XSD_DIR, 'FacturaElectronica_V4.4.xsd'))
        xs = {'xs': 'http://www.w3.org/2001/XMLSchema'}
        enumeration = tree.xpath('//xs:simpleType[@name="TipoTransaccionType"]//xs:enumeration/@value', namespaces=xs)
        self.assertEqual([code for code, __ in fe_enums.TRANSACTION_TYPES], enumeration)

    def test_a_line_is_a_regular_sale_by_default(self):
        self.assertEqual(self._invoice().invoice_line_ids.transaction_type, '01')

    def test_the_xml_carries_the_type_after_the_unit(self):
        for tipo_documento in ('FE', 'NC', 'ND', 'FEC', 'FEE'):
            sb = api_facturae.StringBuilder()
            api_facturae.append_transaction_type(sb, tipo_documento, {'tipoTransaccion': '03'})
            self.assertEqual(str(sb), '<TipoTransaccion>03</TipoTransaccion>', tipo_documento)

    def test_the_ticket_has_no_type(self):
        """The ticket's schema has no TipoTransaccion in its lines."""
        sb = api_facturae.StringBuilder()
        api_facturae.append_transaction_type(sb, 'TE', {'tipoTransaccion': '03'})
        self.assertEqual(str(sb), '')

    def test_the_generator_places_it_between_unit_and_detail(self):
        source = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'models', 'api_facturae.py')).read()
        self.assertTrue(re.search(r"UnidadMedida>'\)\n\s+append_transaction_type\(sb, inv\.tipo_documento, v\)\n"
                                  r"\s+sb\.append\('<Detalle>", source))

    def test_own_use_taxed_is_priced_at_cost(self):
        """03: the price of the line is the product's cost, not its list price, and it stays so."""
        line = self._invoice('03').invoice_line_ids
        self.assertEqual(line.transaction_type, '03')
        self.assertEqual(line.price_unit, 4000.0)
        line.quantity = 5
        self.assertEqual(line.price_unit, 4000.0)

    def test_a_regular_sale_keeps_the_list_price(self):
        self.assertEqual(self._invoice().invoice_line_ids.price_unit, 10000.0)
