import logging

_logger = logging.getLogger(__name__)


def post_init_hook(env):
    if env['res.partner']._cr_spanish_default_lang():
        _logger.info("New contacts default to es_CR (was en_US)")
