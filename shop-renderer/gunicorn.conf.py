"""Resume durable production order recovery after Gunicorn forks a worker."""
import logging


def post_worker_init(worker):
    from membership import PrivateLog
    from server import LIVE_RUNTIME, MEMBERSHIP
    logging.getLogger("gunicorn.access").addFilter(PrivateLog())
    LIVE_RUNTIME.recover_on_worker_start()
    MEMBERSHIP.start()
