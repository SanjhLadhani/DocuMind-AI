from celery import Celery
from celery.signals import worker_process_init

from app.core.config import get_settings
from app.core.logging import setup_logging

s = get_settings()
setup_logging()
celery = Celery("documind", broker=s.redis_broker_url, include=["app.workers.tasks"])
celery.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_transport_options={"visibility_timeout": 3600},
    task_default_queue="ingest",
    task_serializer="json",
    accept_content=["json"],
    task_ignore_result=True,
    worker_hijack_root_logger=False,
    beat_schedule={"reconcile": {"task": "app.workers.tasks.reconcile", "schedule": 30.0}},
    timezone="UTC",
)


@worker_process_init.connect
def _init(**_):
    from app.database import db

    db.reset_pool()
