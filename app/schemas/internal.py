from pydantic import BaseModel


class CronRun(BaseModel):
    job: str
    # False: the job was already queued or running, so no second one was started.
    queued: bool
