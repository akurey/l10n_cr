"""Leave one Hacienda answer (AHC) per electronic key in the field of each document.

Until now a send stored an empty AHC and every check added another one; the binary field reads the oldest attachment
of the document, so documents already accepted showed the empty one. Per invoice or REP payment: an empty AHC goes only
when another one with content exists; of several with content AND the same name (the same key) the newest stays; the
answer of ANOTHER key (a rejected FEC sent again with a new key) is never deleted: it only leaves the field
(res_field = NULL) and stays as an attachment of the document. Plain SQL, no loop per record."""
import logging

_logger = logging.getLogger(__name__)

MODELS = ('account.move', 'account.payment')
FIELD = 'xml_respuesta_tributacion'


def clean_empty_answers(cr):
    """Delete the redundant AHC attachments and detach the answers of other keys from the field; return how many
    were deleted and how many detached."""
    cr.execute("""
        DELETE FROM ir_attachment a
         WHERE a.res_model IN %s AND a.res_field = %s
           AND EXISTS (
               SELECT 1 FROM ir_attachment b
                WHERE b.res_model = a.res_model AND b.res_field = a.res_field AND b.res_id = a.res_id
                  AND b.id <> a.id AND COALESCE(b.file_size, 0) > 0
                  AND (COALESCE(a.file_size, 0) = 0 OR (b.id > a.id AND b.name = a.name)))
    """, (MODELS, FIELD))
    deleted = cr.rowcount
    cr.execute("""
        UPDATE ir_attachment a SET res_field = NULL
         WHERE a.res_model IN %s AND a.res_field = %s AND COALESCE(a.file_size, 0) > 0
           AND EXISTS (
               SELECT 1 FROM ir_attachment b
                WHERE b.res_model = a.res_model AND b.res_field = a.res_field AND b.res_id = a.res_id
                  AND b.id > a.id AND COALESCE(b.file_size, 0) > 0)
    """, (MODELS, FIELD))
    return deleted, cr.rowcount


def migrate(cr, version):
    deleted, detached = clean_empty_answers(cr)
    _logger.info("cr_electronic_invoice: %s redundant AHC attachments deleted, %s of other keys detached from the field",
                 deleted, detached)
