def migrate(cr, version):
    """The zero-rate and exoneration taxes were copies of an IVA and inherited its replacements: a copy was then
    "replaced" by the other exonerated versions, so a 50 % exoneration could be mapped to the 100 % one. Only a domestic
    IVA is replaced by others. Costa Rican companies only: other countries keep their own tax mappings."""
    cr.execute("""
        DELETE FROM account_tax_alternatives alt
         USING account_tax tax, res_company company, res_country country
         WHERE tax.id = alt.src_tax_id
           AND company.id = tax.company_id
           AND country.id = company.account_fiscal_country_id
           AND country.code = 'CR'
           AND tax.is_domestic IS NOT TRUE
    """)
