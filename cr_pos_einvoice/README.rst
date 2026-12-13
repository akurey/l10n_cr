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
invoice; one without it, or with a tax ID without identification type, an electronic ticket; an export customer,
an export invoice. A sale without invoice produces no electronic document.

A refund that is invoiced is a credit note referring to the sale's document, with the payment method of that
document. When the sale has no electronic document, the note is not sent to Hacienda. So is a document whose type
has no electronic sequence on the journal. In both cases the document's history says why. A return with no link to
the original sale is not sent either: issue that credit note from the sale's invoice.

Paid by card, the VAT of the health services at the reduced rate is given back on the document (IVA Devuelto). The
till still charges the whole price: the difference stays as credit on the customer's account.

With ``cr_electronic_invoice_pos`` installed, which numbers the sales of the point of sale itself, this module does
nothing.
