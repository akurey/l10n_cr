"""Repair cr_electronic_invoice's own tax groups that ended up with the wrong country.

data/account_tax_data.xml never set a ``country_id`` on its ``account.tax.group`` records: left to its
default, that field is computed from whichever company is active (and that company's fiscal country) at
the moment the group is created or rewritten. On a database where the company was not yet configured as
Costa Rica, or briefly became another country because another localization's chart template was applied to
it, the group ends up pinned to that other country while every Costa Rica ``account.tax`` using it keeps an
explicit ``country_id`` of Costa Rica. The next time anything writes to one of those taxes (including a
plain module update reloading account_tax_data.xml), ``account.tax.validate_tax_group_id`` raises
"The tax group must have the same country_id as the tax using it.", aborting the update before it reaches
this module's own fix (the XML file now pins the group's country_id to Costa Rica explicitly, same as the
taxes). This repairs any group that already diverged, before that file reloads.
"""


def migrate(cr, version):
    cr.execute("""
        UPDATE account_tax_group g
           SET country_id = cr_country.res_id
          FROM ir_model_data d, ir_model_data cr_country
         WHERE d.module = 'cr_electronic_invoice' AND d.model = 'account.tax.group' AND d.res_id = g.id
           AND cr_country.module = 'base' AND cr_country.name = 'cr'
           AND g.country_id IS DISTINCT FROM cr_country.res_id
    """)
