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

A sale of the point of sale has its document, so the cashier only marks *Invoice* when the customer asks for one:

* **Not marked**: an electronic ticket, to the chosen customer or, when there is none, to *Consumidor final*.
* **Marked** (the point of sale asks for a customer): an electronic invoice to a customer with identification, a
  ticket to one without it.

A sale made without signal gets its document when it is synchronized. The return of a sale that has a document is a
credit note referring to it, marked or not.

An invoice is asked for before the sale is validated: a sale that already has its ticket keeps it.

When the cashier types the identification number of a customer, the name, the identification type and the economic
activity come from Hacienda. When Hacienda does not answer, a warning says so and the sale goes on.

Sales without a document:

* A sale of zero total, and the return of a sale that never had a document.
* One that cannot be documented, because of the customer's data or because it returns and sells in the same order.
  It is saved anyway, with the reason on the order; the filter *Without electronic document* lists them. After
  correcting the data, *Invoice* on the order makes the document. A return and a new sale are made as two orders.

Not to be installed with ``cr_electronic_invoice_pos``, which also numbers the sales of the point of sale.
