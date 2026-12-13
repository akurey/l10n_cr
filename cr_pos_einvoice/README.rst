Costa Rica Electronic Invoicing: Point of Sale
==============================================

The invoices of the standard point of sale are electronic documents for Hacienda: they get their consecutive and
key and follow the electronic invoicing of ``cr_electronic_invoice`` (signature, sending and Hacienda's answer),
like any other invoice. A company of another country, or with electronic invoicing disabled, invoices as usual.

Configuration
-------------

* Set the sequences of electronic invoices, tickets and credit notes on the invoice journal of the point of sale
  (ten digits, no prefix).
* Optionally, set the Hacienda payment method on each payment method of the point of sale. Left empty: cash for a
  cash journal, card otherwise. A sale paid with several methods reports the one of the largest payment.

Usage
-----

The standard point of sale asks for a customer to invoice. A customer with identification gets an electronic
invoice; one without it, an electronic ticket. A refund that is invoiced is a credit note referring to the sale's
document. A sale without invoice produces no electronic document.

Not to be installed with ``cr_electronic_invoice_pos``, which also numbers the sales of the point of sale.
