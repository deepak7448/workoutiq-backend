"""What the model may know about the person (ARCHITECTURE §16 step 5): experience, equipment, goal, the active
program's name and how many strength workouts each muscle group had in the last 4 weeks. Never a name, email,
notes, heart rate or body measurement."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import coach as repo

CONTEXT_WINDOW = timedelta(weeks=4)
NOT_SET = "not set"


async def person_context(session: AsyncSession, user_id: uuid.UUID, now: datetime) -> str:
    facts = await repo.profile_facts(session, user_id)
    groups = await repo.workouts_per_group(session, user_id, now - CONTEXT_WINDOW)
    equipment = ", ".join(facts.get("equipment_ids") or []) or NOT_SET
    trained = ", ".join(f"{group} {workouts}" for group, workouts in groups) or "none logged"
    return "\n".join(
        [
            f"- Experience: {facts.get('experience') or NOT_SET}",
            f"- Goal: {facts.get('goal') or NOT_SET}",
            f"- Equipment: {equipment} (preset: {facts.get('equipment_preset') or NOT_SET})",
            f"- Active program: {facts.get('program') or NOT_SET}",
            f"- Strength workouts per muscle group in the last 4 weeks: {trained}",
        ]
    )
