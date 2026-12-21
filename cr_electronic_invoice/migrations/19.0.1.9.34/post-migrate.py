def migrate(cr, version):
    """The zero-rate and exoneration taxes were copies of an IVA and inherited its replacements: a copy was then
    "replaced" by the other exonerated versions, so a 50 % exoneration could be mapped to the 100 % one. Only a domestic
    IVA (one no fiscal position offers) is replaced by others."""
    cr.execute("""
        DELETE FROM account_tax_alternatives alt
         WHERE EXISTS (SELECT 1 FROM account_fiscal_position_account_tax_rel rel
                        WHERE rel.account_tax_id = alt.src_tax_id)
    """)
