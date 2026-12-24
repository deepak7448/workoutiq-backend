"""Personal-record rules (progress.json `strength`, the phone's `strengthOf`)."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.repositories.workouts import DoneSet
from app.services.progress import e1rm, personal_records

pytestmark = pytest.mark.unit

BENCH, PUSH_UP = uuid.uuid4(), uuid.uuid4()
DAY_1 = datetime(2026, 12, 1, 18, tzinfo=UTC)


def session(day: int, exercise: uuid.UUID, *sets: tuple[float, int]) -> list[DoneSet]:
    workout = uuid.uuid4()
    started = DAY_1 + timedelta(days=day)
    return [
        DoneSet(workout, started, 0, exercise, None, uuid.uuid4(), Decimal(str(kg)), reps)
        for kg, reps in sets
    ]


def records(*sessions: list[DoneSet]) -> dict[str, tuple[Decimal, Decimal, int, datetime]]:
    rows = personal_records([done for done_sets in sessions for done in done_sets], (1, 12))
    return {row["record_type"]: (row["value"], row["kg"], row["reps"], row["achieved_at"]) for row in rows}


def test_epley_with_its_rep_range() -> None:
    assert e1rm(Decimal(100), 1, (1, 12)) == 100
    assert e1rm(Decimal(60), 10, (1, 12)) == pytest.approx(80)
    assert e1rm(Decimal(60), 13, (1, 12)) is None  # high-rep sets give no estimate
    assert e1rm(Decimal(0), 5, (1, 12)) is None


def test_heaviest_set_then_more_reps_and_ties_keep_the_earlier() -> None:
    first = session(0, BENCH, (60, 8), (62.5, 5))
    heavier_reps = session(1, BENCH, (62.5, 6))
    same = session(2, BENCH, (62.5, 6))

    found = records(first, heavier_reps, same)

    assert found["heaviest_set"] == (Decimal("62.5"), Decimal("62.5"), 6, DAY_1 + timedelta(days=1))


def test_best_e1rm_is_the_highest_estimate_not_the_heaviest_set() -> None:
    found = records(session(0, BENCH, (100, 1), (80, 10)))

    assert found["best_e1rm"][:3] == (Decimal("106.67"), Decimal(80), 10)
    assert found["heaviest_set"][:3] == (Decimal(100), Decimal(100), 1)


def test_only_high_rep_sets_give_no_e1rm_record() -> None:
    assert "best_e1rm" not in records(session(0, BENCH, (20, 15)))


def test_a_bodyweight_session_tracks_most_reps() -> None:
    found = records(session(0, PUSH_UP, (0, 15), (0, 12)), session(1, PUSH_UP, (0, 15)))

    assert found == {"most_reps_bodyweight": (Decimal(15), Decimal(0), 15, DAY_1)}


def test_records_are_per_exercise() -> None:
    rows = personal_records([*session(0, BENCH, (60, 8)), *session(0, PUSH_UP, (0, 20))], (1, 12))

    assert {(row["exercise_id"], row["record_type"]) for row in rows} == {
        (BENCH, "heaviest_set"),
        (BENCH, "best_e1rm"),
        (PUSH_UP, "most_reps_bodyweight"),
    }
