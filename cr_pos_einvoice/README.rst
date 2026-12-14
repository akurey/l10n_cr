Costa Rica Electronic Invoicing: Point of Sale
==============================================

The invoices of the standard point of sale are electronic documents for Hacienda: they get their consecutive and
key and follow the electronic invoicing of ``cr_electronic_invoice`` (signature, sending and Hacienda's answer),
like any other invoice. A company of another country, or with electronic invoicing disabled, invoices as usual.

Configuration
-------------

* Set the sequences of electronic invoices, tickets and credit notes on the invoice journal of the point of sale
  (ten digits, no prefix).
* Set the Hacienda payment method on each payment method of the point of sale, above all on cards and SINPE. Left
  empty: cash for a cash journal, card for a payment terminal, bank transfer otherwise. A sale paid with several
  methods lists each one with its amount, four at most: beyond that the smallest ones go together as *Other* (99).
  Change comes out of the cash. A sale partly on account and a credit note report a single method.
* A SINPE Móvil method (Hacienda code 06) asks the cashier for the reference number of each payment and refuses one
  that already paid another sale. *Unique Reference Required* on the payment method turns this on for transfers too.
  The till needs a connection to check the number. A sale already charged that reaches the server with a repeated number is kept, with a note
  on the order to check both payments.
* A sale on account is a credit sale: it keeps the customer's credit term. Without one, or with an immediate one,
  it takes *8 days (point of sale on account)*, whose days can be changed in the payment terms of Accounting. A term that gives time needs its sale
  condition: without it the document is not made and the order says so.

Usage
-----

A sale of the point of sale has its document, so the cashier only marks *Invoice* when the customer asks for one:

* **Not marked**: an electronic ticket, to the chosen customer or, when there is none, to *Consumidor final*.
* **Marked** (the point of sale asks for a customer): an electronic invoice to a customer with identification, a
  ticket to one without it or with a tax ID without identification type.

An export customer gets an export invoice, marked or not.

A sale made without signal gets its document when it is synchronized, with the date and time of the sale and the
situation "without internet" in its key. A sale that reaches the server late but had signal is a normal one. The return of a sale that has a document is a
credit note referring to it, marked or not.

An invoice is asked for before the sale is validated: a sale that already has its ticket keeps it.

When the cashier types the identification number of a customer, the name, the identification type and the economic
activity come from Hacienda. When Hacienda does not answer, a warning says so and the sale goes on.

Sales without a document:

* A sale of zero total, and the return of a sale that never had a document.
* One that cannot be documented, because of the customer's data or because it returns and sells in the same order.
  It is saved anyway, also when an invoice was asked for (the till then says it could not be made), with the reason
  on the order; the filter *Without electronic document* lists them. After correcting the data, *Invoice* on the
  order makes the document. A return and a new sale are made as two orders.

The credit note of a return refers to the sale's document, with the payment method of that document. When the sale has no electronic document, the note is not sent to Hacienda. So is a document whose type
has no electronic sequence on the journal. In both cases the document's history says why. A return with no link to
the original sale is not sent either: issue that credit note from the sale's invoice.

Paid by card, the VAT of the health services at the reduced rate is given back on the document (IVA Devuelto). The
till still charges the whole price: the difference stays as credit on the customer's account.

With ``cr_electronic_invoice_pos`` installed, which numbers the sales of the point of sale itself, this module does
nothing.
