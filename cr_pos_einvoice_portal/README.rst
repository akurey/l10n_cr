Costa Rica Point of Sale Invoice Request
========================================

With ``cr_pos_einvoice`` every sale of the till has an electronic document: a sale without an identified
customer gets an electronic ticket. With this module, the link printed on the receipt (``/pos/ticket``) lets
that customer get an electronic invoice instead.

Once Hacienda has accepted the ticket, the customer fills in the identification, name and e-mail. Then:

* a credit note cancels the ticket (reference code 01, it refers to the ticket);
* an electronic invoice (FE) is issued for the same sale, in the customer's name;
* the money already received stays with the sale: the customer and the account of the ticket end at zero.

Both documents are sent to Hacienda by the usual scheduled action.

A ticket is not converted when the sale was returned (in full or in part), has a credit note, or was left on
the customer's account: those are handled by the company.
