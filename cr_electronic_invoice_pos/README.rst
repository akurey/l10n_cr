.. image:: https://img.shields.io/badge/license-AGPL--3-blue.png
   :target: https://www.gnu.org/licenses/agpl
   :alt: License: AGPL-3

====================================================
POS para Facturación electrónica Costa Rica
====================================================

.. |badge1| image:: https://img.shields.io/badge/maturity-Beta-yellow.png
    :target: https://odoo-community.org/page/development-status
    :alt: Beta
.. |badge2| image:: https://img.shields.io/badge/licence-AGPL--3-blue.png
    :target: http://www.gnu.org/licenses/agpl-3.0-standalone.html
    :alt: License: AGPL-3
.. |badge3| image:: https://img.shields.io/badge/github-OCA%2Faccount--financial--reporting-lightgray.png?logo=github
    :target: https://github.com/OCA/account-financial-reporting/tree/11.0/account_financial_report
    :alt: OCA/account-financial-reporting
.. |badge4| image:: https://img.shields.io/badge/weblate-Translate%20me-F47D42.png
    :target: https://translation.odoo-community.org/projects/account-financial-reporting-11-0/account-financial-reporting-11-0-account_financial_report
    :alt: Translate me on Weblate
.. |badge5| image:: https://img.shields.io/badge/runbot-Try%20me-875A7B.png
    :target: https://runbot.odoo-community.org/runbot/91/11.0
    :alt: Try me on Runbot

|badge1| |badge2| |badge3| |badge4| |badge5| 


Módulo para Odoo que implementa la Facturacion Electronica para Costa Rica actualmente en versión 4.2

- Agrega la generación de los archivos requeridos por el Ministerio de Hacienda al momento de generar una factura
- Importación de facturas de proveedores y el envío del "Mensage Respuesta" (aceptación, aceptación parcial o rechazo).

Más información en: https://www.hacienda.go.cr/ATV/ComprobanteElectronico/frmAnexosyEstructuras.aspx#

**Table of contents**

.. contents::
   :local:

Changelog
=========

19.0.1.0.11
~~~~~~~~~~~

* The status query starts with the orders asked about longest ago, so orders that keep failing cannot hold the whole
  batch.

19.0.1.0.10
~~~~~~~~~~~

* A ticket Hacienda has not answered yet, or does not list yet, stays in the queue and is asked about again. After
  10 checks without a final answer it goes to "error".

19.0.1.0.9
~~~~~~~~~~

* The mail of an accepted ticket is sent again: it was failing on a field that no longer exists.

19.0.1.0.8
~~~~~~~~~~

* When Hacienda cuts in the middle of a status query, the answers already received are kept. A company that cannot
  be reached is skipped until the next run.

19.0.1.0.7
~~~~~~~~~~

* Hacienda being down no longer aborts the till's cron: the order stays in the queue, the company's other orders
  wait for the next run and, after 10 attempts, the order goes to "error". An order that cannot be made goes to
  "error" without stopping the others; a certificate or PIN that cannot sign leaves them queued and is told once.
* An order in "error" alerts the company (activity and urgent e-mail, as for invoices), shows a banner and a
  "Retry Sending" button, which asks Hacienda before sending again, and is found with a search filter.

19.0.1.0.6
~~~~~~~~~~

* A return of a sale Hacienda rejected, and whose invoice was confirmed again with a key of its own, is declared as
  the credit note of that invoice.

19.0.1.0.5
~~~~~~~~~~

* No credit note by hand from the invoice of an order with a key: that invoice has none to refer to. The return is
  made in the point of sale, which declares it.

19.0.1.0.4
~~~~~~~~~~

* The invoice of a sale whose order is the electronic document takes no key of its own when it is reset to draft
  and confirmed again: Hacienda would get the sale twice.

19.0.1.0.3
~~~~~~~~~~

* A return made on the standard Point of Sale of a sale with a key is its credit note: it refers to the sale
  (01 when the whole sale is given back, else 06), also when the return is invoiced, unless the invoice of the
  sale is electronic. The note of an invoice goes to the customer of that invoice.
* A note whose sale has no key is marked with an error instead of stopping the sending of the others.

11.0.1.0.0 (2018-11-01)
~~~~~~~~~~~~~~~~~~~~~~~

* Creation and first draft of the module


Bug Tracker
===========

Bugs are tracked on `GitHub Issues <https://github.com/OdooCR/l10n_cr/issues>`_.
In case of trouble, please check there if your issue has already been reported.
If you spotted it first, help us smashing it by providing a detailed and welcomed
`feedback <https://github.com/OdooCR/l10n_cr/issues/new?body=module:%20l10n_cr%0Aversion:%2011.0%0A%0A**Steps%20to%20reproduce**%0A-%20...%0A%0A**Current%20behavior**%0A%0A**Expected%20behavior**>`_.

Do not contact contributors directly about support or help with technical issues.

Credits
=======

Authors
~~~~~~~
Delfix S.A.
    * Mario Arias <the.clone.master@gmail.com>

* `TechMicro Inc S.A. <https://www.techmicrocr.com>`_
    * Jason Ulloa <jason.ulloa@techmicrocr.com>

Contributors
~~~~~~~~~~~~
* Esteban Monge <estebanmonge@riseup.net>


Maintainers
~~~~~~~~~~~

This module is maintained by the OCA.

.. image:: https://odoo-community.org/logo.png
   :alt: Odoo Community Association
   :target: https://odoo-community.org

OCA, or the Odoo Community Association, is a nonprofit organization whose
mission is to support the collaborative development of Odoo features and
promote its widespread use.

This module is part of the `OCA/l10n_cr <https://github.com/OCA/l10n_cr>`_ project on GitHub.

You are welcome to contribute. To learn how please visit https://odoo-community.org/page/Contribute.
