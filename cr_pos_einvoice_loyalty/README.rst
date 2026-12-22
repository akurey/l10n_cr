Costa Rica Electronic Invoicing: Point of Sale and Loyalty
==========================================================

A discount given by a loyalty program at the point of sale reaches the electronic document with the Hacienda discount
code of the program. Installed on its own when ``cr_pos_einvoice`` and ``pos_loyalty`` are; in a
database that already has both, updating them does not install it: install it.

Set *Discount Code on the Invoice* on the program (04 for a discount by volume, 06 for a promotion...). Left empty,
the discount goes as 07 (commercial), like a discount typed by the cashier.
An order whose programs bring more than three different codes sends them all as 07: a line of the electronic document
takes few.
