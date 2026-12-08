import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """A document marked "processing" is no longer sent again, and until now one Hacienda never got could carry that
    mark. They are flagged to be sent once more (the same signed XML and key, so one it already holds is only reported
    as received); meanwhile they stay "processing"."""
    cr.execute("""
        UPDATE account_move
           SET einvoice_resend = TRUE, error_count = 0, einvoice_error_detail = NULL
         WHERE state = 'posted'
           AND state_tributacion = 'procesando'
           AND (move_type IN ('out_invoice', 'out_refund') OR tipo_documento = 'FEC')
    """)
    _logger.info('E-INV CR - %s documents in process are sent again', cr.rowcount)
