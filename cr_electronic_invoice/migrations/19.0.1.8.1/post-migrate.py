"""Leave one Hacienda answer (AHC) per document.

Until now a send stored an empty AHC and every check added another one; the binary field reads the oldest attachment
of the document, so documents already accepted showed the empty one. Per invoice or REP payment, an empty AHC goes only
when another one with content exists, and of several with content the newest stays. Plain SQL, no loop per record."""
import logging

_logger = logging.getLogger(__name__)

MODELS = ('account.move', 'account.payment')


def clean_empty_answers(cr):
    """Delete the redundant AHC attachments; return how many rows went."""
    cr.execute("""
        DELETE FROM ir_attachment a
         WHERE a.res_model IN %s AND a.res_field = 'xml_respuesta_tributacion'
           AND EXISTS (
               SELECT 1 FROM ir_attachment b
                WHERE b.res_model = a.res_model AND b.res_field = a.res_field AND b.res_id = a.res_id
                  AND b.id <> a.id AND COALESCE(b.file_size, 0) > 0
                  AND (COALESCE(a.file_size, 0) = 0 OR b.id > a.id))
    """, (MODELS,))
    return cr.rowcount


def migrate(cr, version):
    _logger.info("cr_electronic_invoice: %s redundant AHC attachments deleted", clean_empty_answers(cr))
