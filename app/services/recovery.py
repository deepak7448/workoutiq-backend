"""The recovery estimate (spec §19, progress.json `recovery`), the same rules as the phone's
`progress_math.dart recoveryOf`: per muscle, hours since it was last trained and the load of the last 72 h
decide fatigued / recovering / ready. An estimate, not a physiological measurement: always labelled so.

Worked out on each read from the workouts (one query): a stored load would go stale as the hours pass.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import progress as repo
from app.schemas.progress import MuscleRecovery, Recovery, RecoveryStatus
from app.services.progress import ProgressRules

# The least recovered first, for a group's status (progress.json per_group.status).
SEVERITY: dict[RecoveryStatus, int] = {"fatigued": 0, "recovering": 1, "ready": 2}


def status_of(hours: float, load: float, rules: ProgressRules) -> RecoveryStatus:
    if hours < rules.fatigued_hours and load >= rules.fatigued_min_load:
        return "fatigued"
    if hours < rules.recovering_hours:
        return "recovering"
    return "ready"


def muscle_recovery(row: Any, as_of: datetime, rules: ProgressRules) -> MuscleRecovery:
    if row.last_trained_at is None:
        return MuscleRecovery(
            muscle_id=row.muscle_id, status="no_data", last_trained_at=None, hours_since=None, load_72h=0
        )
    hours = (as_of - row.last_trained_at).total_seconds() / 3600
    return MuscleRecovery(
        muscle_id=row.muscle_id,
        status=status_of(hours, row.load, rules),
        last_trained_at=row.last_trained_at,
        hours_since=round(hours, 2),
        load_72h=row.load,
    )


def suggestions(rows: Sequence[Any], muscles: list[MuscleRecovery]) -> list[str]:
    """Muscle groups whose least recovered trained muscle is ready, most hours since trained first, then in
    muscle-group order (`rows` come in that order)."""
    groups: dict[str, list[MuscleRecovery]] = {}
    for row, muscle in zip(rows, muscles, strict=True):
        if muscle.status != "no_data":
            groups.setdefault(row.group_id, []).append(muscle)
    ready = [
        (group_id, min(m.hours_since or 0 for m in trained))
        for group_id, trained in groups.items()
        if min(SEVERITY[m.status] for m in trained) == SEVERITY["ready"]
    ]
    # sorted() is stable, so equal hours keep the group order.
    return [group_id for group_id, _ in sorted(ready, key=lambda pair: -pair[1])]


class RecoveryService:
    def __init__(self, session: AsyncSession, rules: ProgressRules) -> None:
        self.session = session
        self.rules = rules

    async def recovery(self, user_id: uuid.UUID, as_of: datetime) -> Recovery:
        rows = await repo.muscle_loads(
            self.session, user_id, as_of, self.rules.role_weight, self.rules.load_window
        )
        muscles = [muscle_recovery(row, as_of, self.rules) for row in rows]
        return Recovery(as_of=as_of, muscles=muscles, suggestions=suggestions(rows, muscles))
