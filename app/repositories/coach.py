"""The coach's conversations, messages and usage, always scoped to the owner, and the few facts the coach may
send to the model (ARCHITECTURE §16 step 5)."""

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import Row, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.pagination import KeysetPage, KeysetParams
from app.models.auth import Profile, UserGoals
from app.models.catalogue import STRENGTH_TYPES, AnatomicalMuscle, MuscleGroup
from app.models.coach import CoachConversation, CoachMessage, CoachSpendMonthly, CoachUsageDaily
from app.models.programs import WorkoutPlan
from app.models.workouts import UserWorkout, WorkoutExercise, WorkoutSet
from app.repositories.own_exercises import BLOCK_EXERCISE, EXERCISE_TYPE, exercise_muscles, join_exercises

# --- what the model may know ---


async def profile_facts(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    """{goal, experience, equipment_preset, equipment_ids, program}: onboarding answers and the active
    program's name, each None when not set. Nothing else from the profile."""
    query = (
        select(
            UserGoals.goal,
            UserGoals.experience,
            UserGoals.equipment_preset,
            UserGoals.equipment_ids,
            WorkoutPlan.name.label("program"),
        )
        .select_from(Profile)
        .outerjoin(UserGoals, UserGoals.user_id == Profile.user_id)
        .outerjoin(WorkoutPlan, WorkoutPlan.id == Profile.active_plan_id)
        .where(Profile.user_id == user_id)
    )
    row = (await session.execute(query)).mappings().first()
    return dict(row) if row else {}


async def workouts_per_group(
    session: AsyncSession, user_id: uuid.UUID, since: datetime
) -> Sequence[Row[str, int]]:
    """(muscle group, workouts) for workouts started since `since` with a done set of a
    strength exercise, catalogue or own, whose main muscle is in that group, in catalogue order."""
    mapping = exercise_muscles(user_id)
    blocks = select(UserWorkout.id.label("workout_id"), MuscleGroup.key.label("group")).join(
        WorkoutExercise, WorkoutExercise.user_workout_id == UserWorkout.id
    )
    trained = (
        join_exercises(blocks, WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id)
        .join(mapping, mapping.c.exercise_id == BLOCK_EXERCISE)
        .join(AnatomicalMuscle, AnatomicalMuscle.id == mapping.c.muscle_id)
        .join(MuscleGroup, MuscleGroup.id == AnatomicalMuscle.group_id)
        .where(
            UserWorkout.user_id == user_id,
            UserWorkout.started_at >= since,
            mapping.c.role == "primary",
            EXERCISE_TYPE.in_(STRENGTH_TYPES),
            select(WorkoutSet.id)
            .where(WorkoutSet.workout_exercise_id == WorkoutExercise.id, WorkoutSet.done)
            .exists(),
        )
        .subquery()
    )
    query = (
        select(MuscleGroup.key, func.count(trained.c.workout_id.distinct()))
        .join(trained, trained.c.group == MuscleGroup.key)
        .group_by(MuscleGroup.key, MuscleGroup.sort_order)
        .order_by(MuscleGroup.sort_order)
    )
    return (await session.execute(query)).all()


# --- conversations and messages ---


async def add_conversation(session: AsyncSession, user_id: uuid.UUID, title: str | None) -> uuid.UUID:
    query = insert(CoachConversation).values(user_id=user_id, title=title).returning(CoachConversation.id)
    return (await session.execute(query)).scalar_one()


async def owns_conversation(session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID) -> bool:
    query = select(CoachConversation.id).where(
        CoachConversation.id == conversation_id, CoachConversation.user_id == user_id
    )
    return await session.scalar(query) is not None


async def lock_conversation(session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID) -> bool:
    """Like `owns_conversation`, and holds the conversation until the commit, so a delete from another phone
    waits for the messages being added (a delete that committed first makes this False)."""
    query = (
        select(CoachConversation.id)
        .where(CoachConversation.id == conversation_id, CoachConversation.user_id == user_id)
        .with_for_update(key_share=True)
    )
    return await session.scalar(query) is not None


async def touch_conversation(session: AsyncSession, conversation_id: uuid.UUID) -> None:
    await session.execute(
        update(CoachConversation)
        .where(CoachConversation.id == conversation_id)
        .values(updated_at=func.clock_timestamp())
    )


async def delete_conversation(session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID) -> None:
    """Its messages go with it (FK cascade)."""
    await session.execute(
        delete(CoachConversation).where(
            CoachConversation.id == conversation_id, CoachConversation.user_id == user_id
        )
    )


async def delete_conversations(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Every conversation of the person; their messages go with them (FK cascade)."""
    await session.execute(delete(CoachConversation).where(CoachConversation.user_id == user_id))


async def add_message(session: AsyncSession, **values: Any) -> None:
    await session.execute(insert(CoachMessage).values(**values))


async def set_kind(session: AsyncSession, message_id: uuid.UUID, kind: str) -> None:
    await session.execute(update(CoachMessage).where(CoachMessage.id == message_id).values(kind=kind))


async def get_message(
    session: AsyncSession, user_id: uuid.UUID, message_id: uuid.UUID
) -> CoachMessage | None:
    return await session.scalar(
        select(CoachMessage).where(CoachMessage.id == message_id, CoachMessage.user_id == user_id)
    )


async def model_history(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, limit: int
) -> list[tuple[str, str]]:
    """The last `limit` (role, content) the model saw or wrote in the conversation, oldest first. Fixed
    replies and failed answers are left out."""
    query = (
        select(CoachMessage.role, CoachMessage.content)
        .where(
            CoachMessage.conversation_id == conversation_id,
            CoachMessage.user_id == user_id,
            CoachMessage.kind == "model",
        )
        .order_by(CoachMessage.created_at.desc(), CoachMessage.id.desc())
        .limit(limit)
    )
    return [(role, content) for role, content in reversed((await session.execute(query)).all())]


async def conversations_page(
    session: AsyncSession, user_id: uuid.UUID, params: KeysetParams
) -> KeysetPage[CoachConversation]:
    """Latest activity first, keyset-paged on (updated_at, id)."""
    query = (
        select(CoachConversation)
        .where(CoachConversation.user_id == user_id)
        .order_by(CoachConversation.updated_at.desc(), CoachConversation.id.desc())
    )
    result: KeysetPage[CoachConversation] = await apaginate(session, query, params)
    return result


async def messages_page(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, params: KeysetParams
) -> KeysetPage[CoachMessage]:
    """Newest first, keyset-paged on (created_at, id)."""
    query = (
        select(CoachMessage)
        .where(CoachMessage.conversation_id == conversation_id, CoachMessage.user_id == user_id)
        .order_by(CoachMessage.created_at.desc(), CoachMessage.id.desc())
    )
    result: KeysetPage[CoachMessage] = await apaginate(session, query, params)
    return result


# --- usage ---


async def take_message(session: AsyncSession, user_id: uuid.UUID, day: date, daily_limit: int) -> bool:
    """Counts one model answer for the day if the person is under `daily_limit`, in one statement, so parallel
    requests can't pass the cap together."""
    return await count_today(session, user_id, day, CoachUsageDaily.messages, daily_limit)


async def take_fixed_reply(session: AsyncSession, user_id: uuid.UUID, day: date, daily_limit: int) -> bool:
    """Counts one stored fixed reply for the day if the person is under `daily_limit`, like `take_message`."""
    return await count_today(session, user_id, day, CoachUsageDaily.fixed_replies, daily_limit)


async def count_today(
    session: AsyncSession,
    user_id: uuid.UUID,
    day: date,
    counter: InstrumentedAttribute[int],
    daily_limit: int,
) -> bool:
    new = insert(CoachUsageDaily).values(
        {"user_id": user_id, "day": day, "messages": 0, "fixed_replies": 0, "tokens": 0, "cost_inr": 0}
        | {counter.key: 1}
    )
    query = new.on_conflict_do_update(
        index_elements=["user_id", "day"], set_={counter.key: counter + 1}, where=counter < daily_limit
    ).returning(counter)
    return await session.scalar(query) is not None


async def add_usage(
    session: AsyncSession, user_id: uuid.UUID, day: date, messages: int, tokens: int, cost_inr: Decimal
) -> None:
    """After an answer (the day's row exists: `take_message` made it), with the cost added to the month's
    spend too."""
    await session.execute(
        update(CoachUsageDaily)
        .where(CoachUsageDaily.user_id == user_id, CoachUsageDaily.day == day)
        .values(
            messages=CoachUsageDaily.messages + messages,
            tokens=CoachUsageDaily.tokens + tokens,
            cost_inr=CoachUsageDaily.cost_inr + cost_inr,
        )
    )
    spend = insert(CoachSpendMonthly).values(month=day.replace(day=1), cost_inr=cost_inr)
    await session.execute(
        spend.on_conflict_do_update(
            index_elements=["month"], set_={"cost_inr": CoachSpendMonthly.cost_inr + spend.excluded.cost_inr}
        )
    )


async def messages_on(session: AsyncSession, user_id: uuid.UUID, day: date) -> int:
    query = select(CoachUsageDaily.messages).where(
        CoachUsageDaily.user_id == user_id, CoachUsageDaily.day == day
    )
    return await session.scalar(query) or 0


async def month_spend(session: AsyncSession, month: date) -> Decimal:
    """Everyone's coach cost in the month starting on `month` (the budget)."""
    query = select(CoachSpendMonthly.cost_inr).where(CoachSpendMonthly.month == month)
    return await session.scalar(query) or Decimal(0)
