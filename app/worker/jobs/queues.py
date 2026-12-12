"""`report_queue_depth`: every minute, one log line with the number of jobs waiting in each arq queue.
Log metric filters turn it into the `QueueDepth*` metrics and the "queue stuck" alarms (infra/,
ARCHITECTURE §13)."""

from typing import Any

import structlog
from arq.constants import default_queue_name

from app.clients.email import EMAIL_QUEUE
from app.services.uploads import VIDEO_QUEUE

log = structlog.get_logger()

QUEUES = {"default": default_queue_name, "email": EMAIL_QUEUE, "video": VIDEO_QUEUE}


async def report_queue_depth(ctx: dict[str, Any]) -> None:
    async with ctx["redis"].pipeline(transaction=False) as pipe:
        for queue in QUEUES.values():
            pipe.zcard(queue)
        depths = await pipe.execute()
    log.info("queue_depth", **dict(zip(QUEUES, depths, strict=True)))
