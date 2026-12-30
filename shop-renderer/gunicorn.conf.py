"""Resume durable production order recovery after Gunicorn forks a worker."""
def post_worker_init(worker):
    from server import LIVE_RUNTIME, MEMBERSHIP
    LIVE_RUNTIME.recover_on_worker_start()
    MEMBERSHIP.start()
