"""The admin's catalogue screens: exercises and their muscle mapping, muscles and groups, programs, foods
and featured slots (API.md §19). The rules are the admin's own (src/shared/lib/domain/content.ts), checked
again here. Every successful write adds one audit row and bumps the catalogue version (phones and caches
then fetch the change)."""

import itertools
import math
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, error_body, field_problem
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import AdminPage
from app.models.catalogue import AnatomicalMuscle, Exercise, FeaturedItem, MuscleGroup
from app.models.nutrition import FoodPortion, NutritionFood
from app.models.programs import (
    WEEKDAYS,
    WorkoutPlan,
    WorkoutPlanExercise,
    WorkoutPlanRoutine,
    WorkoutPlanSchedule,
)
from app.repositories import admin_content as repo
from app.repositories import catalogue
from app.schemas import admin_content as io
from app.schemas.catalogue import ExerciseMedia, Food, MediaSlot
from app.schemas.errors import ErrorBody
from app.services import audit
from app.services.admin.overview import admin_today
from app.services.admin.people import conflict
from app.services.auth import Caller
from app.services.catalogue import food_body, media_status, muscle_body

# The admin's rules (content.ts): recommended sets "3" or "3-4" (1 to 10), reps "8-12 …", rest "60-90 s";
# a dash may be an en dash (\u2013).
SETS_PATTERN = re.compile(r"^(10|[1-9])(\s?[\u2013-]\s?(10|[1-9]))?$")
REPS_PATTERN = re.compile(r"^\d+(\s?[\u2013-]\s?\d+)?(\s.*)?$")
REST_PATTERN = re.compile(r"^\d+(\s?[\u2013-]\s?\d+)?\s?s$")
SLUG_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
EXERCISE_NAME_MAX = 60
# Program rows (content.ts validateProgram): sets 1-10, rest 0-600 s, weeks 1-52, 1-7 days.
SETS_RANGE = (1, 10)
REST_RANGE = (0, 600)
WEEKS_RANGE = (1, 52)
REPS_MAX = 40
# Foods (content.ts validateFood): per 100 g, energy ≤ 900 kcal, each macro ≤ 100 g; a serving 1-1000 g.
MACRO_MAX = {"kcal": 900, "protein_g": 100, "carbs_g": 100, "fat_g": 100}
PORTION_GRAMS = (1, 1000)
# The routine estimate the admin shows (content.ts estMinutes): 40 s a set plus its rest, in 5-minute steps.
SECONDS_PER_SET = 40
KEY_MAX = 60
# Path words next to `/{key}` routes (`GET /v1/admin/exercises/summary`): never given out as a key.
RESERVED_KEYS = frozenset({"summary"})

Fields = dict[str, dict[str, Any]]


def check(fields: Fields) -> None:
    if fields:
        raise AppError(ErrorCode.VALIDATION_FAILED, fields=fields)


def required(fields: Fields, name: str, value: Any) -> None:
    if not (value.strip() if isinstance(value, str) else value):
        fields[name] = field_problem(FieldError.FIELD_REQUIRED)


def not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND)


def key_from(text: str, fallback: str) -> str:
    """The admin's newId: lower-case words joined by "_"."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:KEY_MAX] or fallback


def estimated_minutes(exercises: list[io.RoutineExerciseInput]) -> int:
    seconds = sum(item.sets * (SECONDS_PER_SET + item.rest_s) for item in exercises)
    return max(5, math.ceil(seconds / 60 / 5) * 5)


def decimal(value: float) -> Decimal:
    return Decimal(str(value))


def in_range(value: float | None, bounds: tuple[int, int]) -> bool:
    return value is not None and bounds[0] <= value <= bounds[1]


def mark_edited(row: Any, caller: Caller) -> None:
    """Every admin write of a catalogue row: who, and the flag that keeps the seed off it from now on."""
    row.updated_by = caller.user.id
    row.admin_edited_at = datetime.now(UTC)


def archive(row: Any, caller: Caller) -> None:
    """An admin delete: the row leaves every list but stays, so its key is never given out again, history
    keeps pointing at it and the seed never brings it back."""
    row.archived_at = datetime.now(UTC)
    mark_edited(row, caller)


def featured_conflict(entry: io.FeaturedEntry) -> AppError:
    """409 `featured` with the entry that blocks (the admin's dialog shows its slot and dates)."""
    return conflict("featured", featured=entry.model_dump(mode="json"))


class AdminContentService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.equipment: dict[str, uuid.UUID] | None = None

    async def equipment_ids(self, keys: list[str]) -> dict[str, uuid.UUID]:
        """The known ones of these equipment keys. Every key is read once per request: an import asks for
        each of its rows (twice), and the list is short."""
        if self.equipment is None:
            self.equipment = await repo.equipment_ids(self.session)
        return {key: self.equipment[key] for key in keys if key in self.equipment}

    async def done(
        self, caller: Caller, action: str, target_type: str, target_id: str, bump: bool = True, **details: Any
    ) -> None:
        """Ends a successful write: its audit row, a new catalogue version (unless the caller bumps it once
        for many writes), one commit."""
        await self.record(caller, action, target_type, target_id, **details)
        if bump:
            await self.save()
        else:
            await self.session.commit()

    async def record(
        self, caller: Caller, action: str, target_type: str, target_id: str, **details: Any
    ) -> None:
        await audit.record(
            self.session,
            actor_user_id=caller.user.id,
            actor_role=caller.role,
            action=action,
            target_type=target_type,
            target_id=target_id,
            details=details,
        )

    async def save(self) -> None:
        """Commits catalogue changes with a new catalogue version (phones and caches fetch them)."""
        await repo.bump_catalog_version(self.session)
        await self.session.commit()

    async def unique_key(self, model: Any, text: str, fallback: str) -> str:
        base = key_from(text, fallback)
        key, n = base, 2
        while key in RESERVED_KEYS or await repo.taken(self.session, model.key, key, None):
            key, n = f"{base}_{n}", n + 1
        return key

    async def featured_use(self, kind: str, key: str) -> FeaturedItem | None:
        return await repo.featured_use(self.session, repo.SLOT_OF[kind], key, admin_today())

    # --- exercises ---

    async def exercises(self, params: io.ExerciseList) -> AdminPage[io.AdminExercise]:
        page = await repo.exercises(self.session, params)
        return page.with_items([exercise_view(row) for row in page.items])

    async def exercise(self, key: str) -> io.AdminExercise:
        return exercise_view(await self.find_exercise(key))

    async def find_exercise(self, key: str, lock: bool = False) -> Exercise:
        row = await repo.exercise(self.session, key, lock)
        if row is None:
            raise not_found()
        return row

    async def usage(self, key: str) -> io.ExerciseUsage:
        return await self.usage_of(await self.find_exercise(key))

    async def usage_of(self, row: Exercise) -> io.ExerciseUsage:
        programs: dict[str, io.ProgramUse] = {}
        for program_key, name, status, routine in await repo.programs_using(self.session, row.id):
            use = programs.setdefault(
                program_key or "", io.ProgramUse(id=program_key or "", name=name, status=status, routines=[])
            )
            use.routines.append(routine)
        custom = await repo.custom_routines_using(self.session, row.id)
        featured = await self.featured_use("exercise", row.key)
        return io.ExerciseUsage(
            programs=list(programs.values()),
            custom=custom,
            any=bool(programs or custom),
            featured=featured_view(featured) if featured else None,
        )

    async def create_exercise(self, caller: Caller, body: io.ExerciseInput) -> io.AdminExercise:
        await repo.lock(self.session, "admin:exercises")
        await self.check_exercise(body, None, full=False)
        row = await self.new_exercise(caller, body)
        await self.done(caller, "exercise.create", "exercise", row.key)
        return await self.exercise(row.key)

    async def new_exercise(self, caller: Caller, body: io.ExerciseInput) -> Exercise:
        """A checked body saved as a draft (not committed). The caller holds the `admin:exercises` lock."""
        row = Exercise(
            key=await self.unique_key(Exercise, body.slug, "exercise"),
            status="draft",
            position=await repo.next_position(self.session, Exercise),
        )
        mark_edited(row, caller)
        await self.fill_exercise(row, body)
        return row

    async def update_exercise(self, caller: Caller, key: str, body: io.ExerciseInput) -> io.AdminExercise:
        row = await self.find_exercise(key, lock=True)
        await repo.lock(self.session, "admin:exercises")
        await self.check_exercise(body, row.id, full=row.status == "published")
        await self.fill_exercise(row, body)
        mark_edited(row, caller)
        await self.done(caller, "exercise.edit", "exercise", key)
        return await self.exercise(key)

    async def fill_exercise(self, row: Exercise, body: io.ExerciseInput) -> None:
        equipment = await self.equipment_ids(body.equipment_ids)
        values = body.model_dump(exclude={"equipment_ids", "unlisted_equipment"})
        for name, value in values.items():
            setattr(row, name, value.strip() if isinstance(value, str) else value)
        row.unlisted_equipment = body.unlisted_equipment.strip() or None
        self.session.add(row)
        await self.session.flush()
        await repo.set_exercise_equipment(self.session, row.id, [equipment[k] for k in body.equipment_ids])

    async def check_exercise(self, body: io.ExerciseInput, self_id: uuid.UUID | None, full: bool) -> None:
        """content.ts validateExercise (a draft here also needs its difficulty and type)."""
        fields: Fields = {}
        name = body.name.strip()
        required(fields, "name", name)
        if len(name) > EXERCISE_NAME_MAX:
            fields["name"] = field_problem(FieldError.TOO_LONG, max=EXERCISE_NAME_MAX)
        elif name and await repo.taken(self.session, Exercise.name, name, self_id):
            fields["name"] = field_problem(FieldError.ALREADY_USED)
        if not SLUG_PATTERN.match(body.slug):
            fields["slug"] = field_problem(FieldError.FIELD_INVALID)
        elif await repo.taken(self.session, Exercise.slug, body.slug, self_id):
            fields["slug"] = field_problem(FieldError.ALREADY_USED)
        for name_ in ("category", "difficulty", "exercise_type"):
            required(fields, name_, getattr(body, name_))
        known = await self.equipment_ids(body.equipment_ids)
        if len(known) != len(set(body.equipment_ids)) or len(body.equipment_ids) != len(
            set(body.equipment_ids)
        ):
            fields["equipment_ids"] = field_problem(FieldError.FIELD_INVALID)
        if full:
            check_full_exercise(body, fields)
        check(fields)

    async def publish_exercise(self, caller: Caller, key: str) -> io.AdminExercise:
        await self.publish(caller, key)
        return await self.exercise(key)

    async def publish(self, caller: Caller, key: str, bump: bool = True, **details: Any) -> None:
        row = await self.find_exercise(key, lock=True)
        fields: Fields = {}
        check_full_exercise(exercise_input(row), fields)
        check(fields)
        if not any(m.role == "primary" for m in row.muscles):
            raise conflict("no_primary_muscle")
        row.status = "published"
        mark_edited(row, caller)
        await self.done(caller, "exercise.publish", "exercise", key, bump, **details)

    async def unpublish_exercise(self, caller: Caller, key: str) -> io.AdminExercise:
        await self.unpublish(caller, key)
        return await self.exercise(key)

    async def unpublish(self, caller: Caller, key: str, bump: bool = True, **details: Any) -> None:
        row = await self.find_exercise(key, lock=True)
        if featured := await self.featured_use("exercise", key):
            raise featured_conflict(featured_view(featured))
        published = {
            program_key: name
            for program_key, name, status, _ in await repo.programs_using(self.session, row.id)
            if status == "published"
        }
        if published:
            programs = [{"id": program_key, "name": name} for program_key, name in published.items()]
            raise conflict("published_programs", programs=programs)
        row.status = "draft"
        mark_edited(row, caller)
        await self.done(caller, "exercise.unpublish", "exercise", key, bump, **details)

    async def delete_exercise(self, caller: Caller, key: str, bump: bool = True, **details: Any) -> None:
        """Blocked while featured or in any program or person's routine; else archived."""
        row = await self.find_exercise(key, lock=True)
        usage = await self.usage_of(row)
        if usage.featured:
            raise featured_conflict(usage.featured)
        if usage.any:
            raise conflict("in_use", usage=usage.model_dump(mode="json"))
        archive(row, caller)
        await self.done(caller, "exercise.delete", "exercise", key, bump, name=row.name, **details)

    async def bulk(self, caller: Caller, body: io.BulkRequest) -> io.BulkResult:
        """The single action for each id in turn, each its own transaction with its own audit row: a blocked
        one changes nothing and doesn't stop the others. One new catalogue version at the end, not one per id
        (each would make phones and caches fetch the catalogue again)."""
        actions = {"publish": self.publish, "unpublish": self.unpublish, "delete": self.delete_exercise}
        act = actions[body.action]
        results = []
        for key in body.ids:
            try:
                await act(caller, key, bump=False, via="bulk")
            except AppError as error:
                await self.session.rollback()
                await self.session.refresh(caller.user)  # a rollback expires it; the next item reads it
                blocked = ErrorBody.model_validate(error_body(error, request_id=None))
                results.append(io.BulkOutcome(id=key, result="blocked", error=blocked))
            else:
                results.append(io.BulkOutcome(id=key, result="done", error=None))
        if any(result.result == "done" for result in results):
            await self.save()
        return io.BulkResult(results=results)

    async def exercises_summary(self) -> io.ExercisesSummary:
        total, published, draft, media_pending = await repo.exercises_summary(self.session)
        return io.ExercisesSummary(total=total, published=published, draft=draft, media_pending=media_pending)

    # --- mapping ---

    async def mapping(self, key: str) -> io.Mapping:
        row = await self.find_exercise(key)
        return mapping_of(row)

    async def save_mapping(self, caller: Caller, key: str, body: io.Mapping) -> io.Mapping:
        """At least one primary; a muscle once; only known muscles (content.ts validateMapping)."""
        row = await self.find_exercise(key, lock=True)
        await repo.lock(self.session, "admin:exercises")  # for set_mapping's next position
        names = body.primary + body.secondary
        muscles = await repo.muscle_ids(self.session, names)
        fields: Fields = {}
        for side, keys in (("primary", body.primary), ("secondary", body.secondary)):
            if set(keys) - muscles.keys():
                fields[side] = field_problem(FieldError.FIELD_INVALID)
        if not body.primary:
            fields["primary"] = field_problem(FieldError.FIELD_REQUIRED)
        if len(set(names)) != len(names):
            fields.setdefault("secondary", field_problem(FieldError.FIELD_INVALID))
        check(fields)
        roles = {muscles[k]: "primary" for k in body.primary} | {
            muscles[k]: "secondary" for k in body.secondary
        }
        await repo.set_mapping(self.session, row.id, roles)
        mark_edited(row, caller)
        await self.done(caller, "mapping.edit", "exercise", key)
        return await self.mapping(key)

    async def exercises_for(self, muscle_key: str) -> io.MuscleExercises:
        muscle = await self.find_muscle(muscle_key)
        keys = await repo.exercises_mapping(self.session, muscle.id)
        return io.MuscleExercises(
            muscle=io.MuscleRef(id=muscle.key, display_name=muscle.display_name), exercise_ids=list(keys)
        )

    # --- muscles and groups ---

    async def muscles(self, params: io.MuscleList) -> AdminPage[io.AdminMuscle]:
        page = await repo.muscles(self.session, params)
        return page.with_items([admin_muscle(row) for row in page.items])

    async def muscle(self, key: str) -> io.AdminMuscle:
        return admin_muscle(await self.find_muscle(key))

    async def find_muscle(self, key: str, lock: bool = False) -> AnatomicalMuscle:
        row = await repo.muscle(self.session, key, lock)
        if row is None:
            raise not_found()
        return row

    async def update_muscle(self, caller: Caller, key: str, body: io.MuscleInput) -> io.AdminMuscle:
        """Muscles are never created or deleted here: their ids are shared with the apps' 3D meshes."""
        row = await self.find_muscle(key, lock=True)
        fields: Fields = {}
        for name in ("display_name", "location", "primary_function"):
            required(fields, name, getattr(body, name))
        group = await repo.group(self.session, body.group)
        if group is None:
            fields["group"] = field_problem(FieldError.FIELD_INVALID)
        related = await repo.muscle_ids(self.session, body.related)
        if (
            key in body.related
            or set(body.related) - related.keys()
            or len(set(body.related)) != len(body.related)
        ):
            fields["related"] = field_problem(FieldError.FIELD_INVALID)
        check(fields)
        row.display_name = body.display_name.strip()
        row.common_name = body.common_name.strip()
        row.group_id = group.id  # type: ignore[union-attr]  # checked above
        row.location = body.location.strip()
        row.primary_function = body.primary_function.strip()
        row.secondary_function = body.secondary_function.strip() or None
        mark_edited(row, caller)
        await repo.set_related(self.session, row.id, [related[k] for k in body.related])
        await self.done(caller, "muscle.edit", "muscle", key)
        return await self.muscle(key)

    async def groups(self) -> list[io.AdminMuscleGroup]:
        counts = await repo.group_muscle_counts(self.session)
        return [group_view(row, counts.get(row.id, 0)) for row in await catalogue.muscle_groups(self.session)]

    async def create_group(self, caller: Caller, body: io.NewGroup) -> io.AdminMuscleGroup:
        await repo.lock(self.session, "admin:muscle_groups")
        name = await self.group_name(body.name, None)
        row = MuscleGroup(
            key=await self.unique_key(MuscleGroup, name, "group"),
            display_name=name,
            group_word=name,
            sort_order=body.order,
            custom=True,
        )
        mark_edited(row, caller)
        self.session.add(row)
        await self.session.flush()
        await self.done(caller, "muscle_group.create", "muscle_group", row.key)
        return group_view(row, 0)

    async def rename_group(self, caller: Caller, key: str, body: io.GroupName) -> io.AdminMuscleGroup:
        row = await self.find_group(key, lock=True)
        await repo.lock(self.session, "admin:muscle_groups")
        row.display_name = await self.group_name(body.name, row.id)
        mark_edited(row, caller)
        await self.done(caller, "muscle_group.edit", "muscle_group", key)
        counts = await repo.group_muscle_counts(self.session)
        return group_view(row, counts.get(row.id, 0))

    async def delete_group(self, caller: Caller, key: str) -> None:
        row = await self.find_group(key, lock=True)
        if not row.custom:
            raise conflict("builtin_group")
        if await repo.group_has_muscles(self.session, row.id):
            raise conflict("group_not_empty")
        archive(row, caller)
        await self.done(caller, "muscle_group.delete", "muscle_group", key, name=row.display_name)

    async def find_group(self, key: str, lock: bool = False) -> MuscleGroup:
        row = await repo.group(self.session, key, lock)
        if row is None:
            raise not_found()
        return row

    async def group_name(self, text: str, self_id: uuid.UUID | None) -> str:
        name = text.strip()
        fields: Fields = {}
        required(fields, "name", name)
        if name and await repo.taken(self.session, MuscleGroup.display_name, name, self_id):
            fields["name"] = field_problem(FieldError.ALREADY_USED)
        check(fields)
        return name

    async def summary(self) -> dict[str, io.MuscleSummary]:
        """Two queries for every muscle."""
        counts = await repo.mapped_exercise_counts(self.session)
        return {
            key: io.MuscleSummary(exercises=counts.get(key, 0))
            for key in await repo.muscle_keys(self.session)
        }

    # --- programs ---

    async def programs(self, params: io.ProgramList) -> AdminPage[io.AdminProgram]:
        page = await repo.programs(self.session, params)
        return page.with_items([program_view(row) for row in page.items])

    async def programs_summary(self) -> io.ProgramsSummary:
        total, published, draft, premium = await repo.programs_summary(self.session)
        return io.ProgramsSummary(total=total, published=published, draft=draft, premium=premium)

    async def program(self, key: str) -> io.AdminProgram:
        return program_view(await self.find_program(key))

    async def find_program(self, key: str, lock: bool = False) -> WorkoutPlan:
        row = await repo.program(self.session, key, lock)
        if row is None:
            raise not_found()
        return row

    async def create_program(self, caller: Caller, body: io.ProgramInput) -> io.AdminProgram:
        await repo.lock(self.session, "admin:programs")
        row = WorkoutPlan(
            kind="program",
            key=await self.unique_key(WorkoutPlan, body.name, "program"),
            status="draft",
            routines=[],
        )
        mark_edited(row, caller)
        await self.fill_program(row, body)
        await self.done(caller, "program.create", "program", row.key or "")
        return await self.program(row.key or "")

    async def update_program(self, caller: Caller, key: str, body: io.ProgramInput) -> io.AdminProgram:
        row = await self.find_program(key, lock=True)
        await repo.lock(self.session, "admin:programs")
        await self.fill_program(row, body)
        mark_edited(row, caller)
        await self.done(caller, "program.edit", "program", key)
        return await self.program(key)

    async def fill_program(self, row: WorkoutPlan, body: io.ProgramInput) -> None:
        """content.ts validateProgram, plus routine ids nobody else has or had; a published program takes
        published exercises only. Then the routines are saved by id and the schedule replaced."""
        exercises = await repo.exercise_ids(
            self.session, {item.exercise_id for routine in body.routines for item in routine.exercises}
        )
        category = await repo.category_id(self.session, body.category_id)
        fields = program_problems(body, exercises.keys(), category is not None)
        # Routine ids are global and never reused: a logged workout keeps its routine's id.
        sent_keys = [routine.id for routine in body.routines if routine.id]
        taken = await repo.routine_keys_taken(self.session, sent_keys, row.id)
        for i, routine in enumerate(body.routines):
            if routine.id in taken:
                fields[f"routines[{i}].id"] = field_problem(FieldError.ALREADY_USED)
        check(fields)
        if row.status == "published" and any(status != "published" for _, status in exercises.values()):
            raise conflict("draft_exercise")
        row.name = body.name.strip()
        row.category_id = category
        row.level = body.level
        row.weeks = body.weeks
        row.days_per_week = body.days_per_week
        row.access = body.access
        row.description = body.description.strip()
        self.session.add(row)
        await self.session.flush()
        await repo.clear_schedule(self.session, row.id)
        routine_ids = await self.save_routines(row, body.routines, exercises)
        self.session.add_all(
            WorkoutPlanSchedule(
                plan_id=row.id, weekday=day.day, routine_id=day_routine(day, body.routines, routine_ids)
            )
            for day in body.schedule
        )
        await self.session.flush()

    async def save_routines(
        self,
        row: WorkoutPlan,
        routines: list[io.RoutineInput],
        exercises: dict[str, tuple[uuid.UUID, str]],
    ) -> list[uuid.UUID]:
        """Upserts the routines by id (a new one gets the next free id) and rewrites their exercises; returns
        the routine row ids in order. Removed routines are archived. What only the seed writes stays: target
        weights."""
        sent = [routine.id for routine in routines if routine.id]
        await repo.archive_routines_except(self.session, row.id, sent)
        new_keys = iter(await self.new_routine_keys(row.key or "", sent, len(routines) - len(sent)))
        keys = [routine.id or next(new_keys) for routine in routines]
        kept = {routine.key: routine for routine in row.routines if routine.key in sent}
        seed_only = {(key, item.exercise_id): item for key, old in kept.items() for item in old.exercises}
        await repo.clear_routine_exercises(self.session, [old.id for old in kept.values()])
        saved_rows = []
        for position, (key, routine) in enumerate(zip(keys, routines, strict=True)):
            saved = kept.get(key) or WorkoutPlanRoutine(plan_id=row.id, key=key)
            saved.name, saved.focus, saved.position = routine.name.strip(), routine.focus.strip(), position
            saved.estimated_minutes = estimated_minutes(routine.exercises)
            self.session.add(saved)
            saved_rows.append(saved)
        await self.session.flush()
        for key, saved, routine in zip(keys, saved_rows, routines, strict=True):
            for n, item in enumerate(routine.exercises):
                exercise_id = exercises[item.exercise_id][0]
                old_item = seed_only.get((key, exercise_id))
                self.session.add(
                    WorkoutPlanExercise(
                        routine_id=saved.id,
                        exercise_id=exercise_id,
                        position=n,
                        sets=item.sets,
                        reps=item.reps.strip(),
                        rest_s=item.rest_s,
                        notes=item.notes,
                        target_kg=old_item.target_kg if old_item else None,
                    )
                )
        return [saved.id for saved in saved_rows]

    async def new_routine_keys(self, program_key: str, sent: list[str], count: int) -> list[str]:
        """`count` ids `{program}_r{n}` with the lowest free n; every routine ever made (archived ones too)
        and the ids sent with this save count as taken. The caller holds the programs lock."""
        if not count:
            return []
        base = f"{program_key[: KEY_MAX - 4]}_r"  # room for n up to 6 digits in a 64-character key
        taken = await repo.routine_keys_starting(self.session, base) | set(sent)
        free = (f"{base}{n}" for n in itertools.count(1) if f"{base}{n}" not in taken)
        return list(itertools.islice(free, count))

    async def publish_program(self, caller: Caller, key: str) -> io.AdminProgram:
        row = await self.find_program(key, lock=True)
        exercises = [item.exercise for routine in row.routines for item in routine.exercises]
        if any(exercise is None or exercise.status != "published" for exercise in exercises):
            raise conflict("draft_exercise")
        row.status = "published"
        mark_edited(row, caller)
        await self.done(caller, "program.publish", "program", key)
        return await self.program(key)

    async def unpublish_program(self, caller: Caller, key: str) -> io.AdminProgram:
        row = await self.find_program(key, lock=True)
        if featured := await self.featured_use("program", key):
            raise featured_conflict(featured_view(featured))
        row.status = "draft"
        mark_edited(row, caller)
        await self.done(caller, "program.unpublish", "program", key)
        return await self.program(key)

    async def delete_program(self, caller: Caller, key: str) -> None:
        """Blocked while featured; else archived (people who follow it keep their history)."""
        row = await self.find_program(key, lock=True)
        if featured := await self.featured_use("program", key):
            raise featured_conflict(featured_view(featured))
        archive(row, caller)
        await self.done(caller, "program.delete", "program", key, name=row.name)

    # --- foods ---

    async def foods(self, params: io.FoodList) -> AdminPage[Food]:
        page = await repo.foods(self.session, params)
        return page.with_items([food_body(row) for row in page.items])

    async def foods_summary(self) -> io.FoodsSummary:
        diets = ("veg", "vegan", "egg", "non_veg")
        total, *per_diet = await repo.foods_summary(self.session, diets)
        return io.FoodsSummary(total=total, **dict(zip(diets, per_diet, strict=True)))

    async def food(self, key: str) -> Food:
        return food_body(await self.find_food(key))

    async def find_food(self, key: str, lock: bool = False) -> NutritionFood:
        row = await repo.food(self.session, key, lock)
        if row is None:
            raise not_found()
        return row

    async def create_food(self, caller: Caller, body: io.FoodInput) -> Food:
        await repo.lock(self.session, "admin:foods")
        await self.check_food(body, None)
        row = NutritionFood(
            key=await self.unique_key(NutritionFood, body.display_name, "food"), estimate=True
        )
        mark_edited(row, caller)
        await self.fill_food(row, body)
        await self.done(caller, "food.create", "food", row.key)
        return await self.food(row.key)

    async def update_food(self, caller: Caller, key: str, body: io.FoodInput) -> Food:
        row = await self.find_food(key, lock=True)
        await repo.lock(self.session, "admin:foods")
        await self.check_food(body, row.id)
        in_use = await repo.portions_in_use(self.session, row.id)
        kept = {p.id for p in body.portions if p.id}
        if in_use - kept:
            raise conflict("in_use", portions=sorted(in_use - kept))
        await self.fill_food(row, body)
        mark_edited(row, caller)
        await self.done(caller, "food.edit", "food", key)
        return await self.food(key)

    async def check_food(self, body: io.FoodInput, self_id: uuid.UUID | None) -> None:
        """content.ts validateFood."""
        fields: Fields = {}
        name = body.display_name.strip()
        required(fields, "display_name", name)
        if name and await repo.taken(self.session, NutritionFood.display_name, name, self_id):
            fields["display_name"] = field_problem(FieldError.ALREADY_USED)
        for field in ("category", "state", "source", "diet_tags"):
            required(fields, field, getattr(body, field))
        for field, top in MACRO_MAX.items():
            if not in_range(getattr(body, field), (0, top)):
                fields[field] = field_problem(FieldError.TOO_LARGE, max=top)
        if body.protein_g + body.carbs_g + body.fat_g > 100:
            fields["macros"] = field_problem(FieldError.TOO_LARGE, max=100)
        for n, portion in enumerate(body.portions):
            required(fields, f"portions[{n}].label", portion.label)
            if not in_range(portion.grams, PORTION_GRAMS):
                fields[f"portions[{n}].grams"] = field_problem(FieldError.FIELD_INVALID)
        ids = [p.id for p in body.portions if p.id]
        if len(ids) != len(set(ids)):
            fields["portions"] = field_problem(FieldError.FIELD_INVALID)
        check(fields)

    async def fill_food(self, row: NutritionFood, body: io.FoodInput) -> None:
        """Portions are saved by id: a kept one keeps its row (people's logs point at it); the others go."""
        row.display_name = body.display_name.strip()
        row.category = body.category.strip()
        row.state = body.state.strip()
        row.kcal_100g = decimal(body.kcal)
        row.protein_g_100g = decimal(body.protein_g)
        row.carbs_g_100g = decimal(body.carbs_g)
        row.fat_g_100g = decimal(body.fat_g)
        row.diet_tags = list(dict.fromkeys(body.diet_tags))
        row.source = body.source.strip()
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row, ["portions"])
        existing = {p.key: p for p in row.portions}
        sent = {p.id for p in body.portions if p.id in existing}
        for key in existing.keys() - sent:
            await self.session.delete(existing[key])
        await self.session.flush()
        taken = set(sent)
        for position, portion in enumerate(body.portions):
            saved = existing.get(portion.id) if portion.id in sent else None
            if saved is None:
                key = (
                    portion.id
                    if portion.id and portion.id not in taken
                    else key_from(portion.label, "serving")
                )
                while key in taken:
                    key = f"{key}_{position}"
                taken.add(key)
                saved = FoodPortion(food_id=row.id, key=key)
                self.session.add(saved)
            saved.label = portion.label.strip()
            saved.grams = decimal(portion.grams)
            saved.approx = portion.approx
            saved.basis = portion.basis
            saved.flag = portion.flag
            saved.position = position
        await self.session.flush()

    async def delete_food(self, caller: Caller, key: str) -> None:
        """Blocked while featured; else archived (logs and meal plans keep pointing at it)."""
        row = await self.find_food(key, lock=True)
        if featured := await self.featured_use("food", key):
            raise featured_conflict(featured_view(featured))
        archive(row, caller)
        await self.done(caller, "food.delete", "food", key, name=row.display_name)

    # --- featured ---

    async def featured(self, params: io.FeaturedList) -> AdminPage[io.FeaturedRow]:
        page = await repo.featured(self.session, params)
        return page.with_items(await self.featured_rows(page.items))

    async def featured_rows(self, rows: Sequence[FeaturedItem]) -> list[io.FeaturedRow]:
        names = await repo.featured_names(self.session, {row.id for row in rows})
        return [io.FeaturedRow(**featured_view(row).model_dump(), item_name=names[row.id]) for row in rows]

    async def create_featured(self, caller: Caller, body: io.FeaturedInput) -> io.FeaturedEntry:
        await self.check_featured(body, None, reason="overlap")
        row = FeaturedItem(slot=body.slot, item_key=body.item_id, start_on=body.start, end_on=body.end)
        self.session.add(row)
        await self.session.flush()
        await self.done(caller, "featured.create", "featured", str(row.id))
        return featured_view(row)

    async def update_featured(
        self, caller: Caller, item_id: uuid.UUID, body: io.FeaturedInput
    ) -> io.FeaturedEntry:
        row = await self.find_featured(item_id)
        await self.check_featured(body, item_id, reason="overlap")
        row.slot, row.item_key, row.start_on, row.end_on = body.slot, body.item_id, body.start, body.end
        await self.done(caller, "featured.edit", "featured", str(item_id))
        return featured_view(row)

    async def remove_featured(self, caller: Caller, item_id: uuid.UUID) -> io.FeaturedEntry:
        row = await self.find_featured(item_id)
        removed = featured_view(row)
        await self.session.delete(row)
        await self.done(caller, "featured.delete", "featured", str(item_id), name=row.item_key)
        return removed

    async def restore_featured(
        self, caller: Caller, item_id: uuid.UUID, body: io.FeaturedRestore
    ) -> io.FeaturedEntry:
        """Undo of remove: the same entry (same id) back, if its dates are still free."""
        await self.check_featured(body, None, reason="undo_clash")
        if await self.session.get(FeaturedItem, item_id):
            raise conflict("undo_clash", clash=str(item_id))
        row = FeaturedItem(
            id=item_id, slot=body.slot, item_key=body.item_id, start_on=body.start, end_on=body.end
        )
        self.session.add(row)
        await self.session.flush()
        await self.done(caller, "featured.create", "featured", str(row.id))
        return featured_view(row)

    async def find_featured(self, item_id: uuid.UUID) -> FeaturedItem:
        row = await repo.featured_item(self.session, item_id)
        if row is None:
            raise not_found()
        return row

    async def check_featured(self, body: io.FeaturedInput, self_id: uuid.UUID | None, reason: str) -> None:
        """Dates in order, a published item, no overlap in the slot (dates inclusive)."""
        await repo.lock(self.session, f"admin:featured:{body.slot}")
        fields: Fields = {}
        if body.end < body.start:
            fields["end"] = field_problem(FieldError.FIELD_INVALID)
        if not await repo.published_item(self.session, body.slot, body.item_id):
            fields["item_id"] = field_problem(FieldError.FIELD_INVALID)
        check(fields)
        clash = await repo.featured_clash(self.session, body.slot, body.start, body.end, self_id)
        if clash is None:
            return
        # The clashing entry with its item's name, so the dialog can say what holds those dates.
        [row] = await self.featured_rows([clash])
        raise conflict(reason, clash=str(clash.id), featured=row.model_dump(mode="json"))


# --- views and pure checks ---


def exercise_view(row: Exercise) -> io.AdminExercise:
    slots = {slot.kind: MediaSlot(status=slot.status, url=None) for slot in row.media}
    pending = MediaSlot(status="pending", url=None)
    return io.AdminExercise(
        id=row.key,
        name=row.name,
        slug=row.slug,
        category=row.category,
        description=row.description,
        difficulty=row.difficulty,
        exercise_type=row.exercise_type,
        equipment_ids=[item.key for item in row.equipment],
        equipment_match=row.equipment_match,
        unlisted_equipment=row.unlisted_equipment,
        starting_position=row.starting_position,
        movement_steps=row.movement_steps,
        breathing=row.breathing,
        common_mistakes=row.common_mistakes,
        safety=row.safety,
        recommended_sets=row.recommended_sets,
        recommended_reps=row.recommended_reps,
        recommended_rest=row.recommended_rest,
        thumbnail=None,
        media=ExerciseMedia(image=slots.get("image", pending), video=slots.get("video", pending)),
        media_status=media_status(row),
        status=row.status,
        updated=row.admin_edited_at.date() if row.admin_edited_at else None,
        updated_by=row.updated_by,
    )


def exercise_input(row: Exercise) -> io.ExerciseInput:
    return io.ExerciseInput.model_validate(
        exercise_view(row).model_dump(
            exclude={"id", "thumbnail", "media", "media_status", "status", "updated", "updated_by"}
        )
        | {"unlisted_equipment": row.unlisted_equipment or ""}
    )


def check_full_exercise(body: io.ExerciseInput, fields: Fields) -> None:
    """What publishing needs (content.ts validateExercise with `full`)."""
    for name in ("description", "equipment_ids", "starting_position", "movement_steps", "breathing"):
        required(fields, name, getattr(body, name))
    for n, step in enumerate(body.movement_steps):
        required(fields, f"movement_steps[{n}]", step)
    if not any(item.strip() for item in body.safety):
        fields["safety"] = field_problem(FieldError.FIELD_REQUIRED)
    patterns = {
        "recommended_sets": SETS_PATTERN,
        "recommended_reps": REPS_PATTERN,
        "recommended_rest": REST_PATTERN,
    }
    for name, pattern in patterns.items():
        if not pattern.match(getattr(body, name).strip()):
            fields[name] = field_problem(FieldError.FIELD_INVALID)


def mapping_of(row: Exercise) -> io.Mapping:
    ordered = sorted(row.muscles, key=lambda m: m.muscle.key)
    return io.Mapping(
        primary=[m.muscle.key for m in ordered if m.role == "primary"],
        secondary=[m.muscle.key for m in ordered if m.role == "secondary"],
    )


def admin_muscle(row: AnatomicalMuscle) -> io.AdminMuscle:
    return io.AdminMuscle(**muscle_body(row).model_dump(), updated_at=row.updated_at)


def group_view(row: MuscleGroup, muscles: int) -> io.AdminMuscleGroup:
    return io.AdminMuscleGroup(
        id=row.key,
        display_name=row.display_name,
        group_word=row.group_word,
        icon=row.icon,
        icon_label=row.icon_label,
        order=row.sort_order,
        custom=row.custom,
        muscles=muscles,
    )


def program_problems(body: io.ProgramInput, exercise_keys: Any, category_known: bool) -> Fields:
    """content.ts validateProgram, plus: known category and exercises, routine ids used once."""
    fields: Fields = {}
    required(fields, "name", body.name)
    required(fields, "level", body.level)
    if not category_known:
        fields["category_id"] = field_problem(FieldError.FIELD_INVALID)
    if body.weeks is not None and not in_range(body.weeks, WEEKS_RANGE):
        fields["weeks"] = field_problem(FieldError.FIELD_INVALID)
    if not in_range(body.days_per_week, (1, 7)):
        fields["days_per_week"] = field_problem(FieldError.FIELD_INVALID)
    required(fields, "routines", body.routines)
    routine_ids = [routine.id for routine in body.routines if routine.id]
    if len(set(routine_ids)) != len(routine_ids):
        fields["routines"] = field_problem(FieldError.FIELD_INVALID)
    for i, routine in enumerate(body.routines):
        required(fields, f"routines[{i}].name", routine.name)
        required(fields, f"routines[{i}].exercises", routine.exercises)
        for n, item in enumerate(routine.exercises):
            base = f"routines[{i}].exercises[{n}]"
            problems: dict[str, bool] = {
                "exercise_id": item.exercise_id not in exercise_keys,
                "sets": not in_range(item.sets, SETS_RANGE),
                "reps": not item.reps.strip() or len(item.reps.strip()) > REPS_MAX,
                "rest_s": not in_range(item.rest_s, REST_RANGE),
            }
            for name, bad in problems.items():
                if bad:
                    fields[f"{base}.{name}"] = field_problem(FieldError.FIELD_INVALID)
    days = [day.day for day in body.schedule]
    scheduled = [day for day in body.schedule if day.routine_id or day.routine_index is not None]
    if (
        len(set(days)) != len(days)
        or any(not names_one_routine(day, routine_ids, len(body.routines)) for day in scheduled)
        or ("days_per_week" not in fields and len(scheduled) != body.days_per_week)
    ):
        fields["schedule"] = field_problem(FieldError.FIELD_INVALID)
    return fields


def names_one_routine(day: io.ScheduleInput, routine_ids: list[str], routine_count: int) -> bool:
    if day.routine_index is not None:
        return day.routine_id is None and day.routine_index < routine_count
    return day.routine_id in routine_ids


def day_routine(
    day: io.ScheduleInput, routines: list[io.RoutineInput], row_ids: list[uuid.UUID]
) -> uuid.UUID | None:
    """The row id of the day's routine (None = rest day); program_problems checked the day."""
    if day.routine_index is not None:
        return row_ids[day.routine_index]
    if day.routine_id is None:
        return None
    position = [routine.id for routine in routines].index(day.routine_id)
    return row_ids[position]


def routine_item_view(item: WorkoutPlanExercise) -> dict[str, Any]:
    """A program's exercise row with the exercise's name and status (joined-loaded with the row)."""
    exercise = item.exercise
    if exercise is None:
        raise ValueError(
            "a catalogue program row without a catalogue exercise"
        )  # the admin's rules rule it out
    return {
        "exercise_id": exercise.key,
        "name": exercise.name,
        "status": exercise.status,
        "sets": item.sets,
        "reps": item.reps,
        "rest_s": item.rest_s,
        "notes": item.notes,
    }


def program_view(row: WorkoutPlan) -> io.AdminProgram:
    days = sorted(row.schedule, key=lambda day: WEEKDAYS.index(day.weekday))
    return io.AdminProgram.model_validate(
        {
            "id": row.key,
            "name": row.name,
            "category_id": row.category.key if row.category else None,
            "level": row.level,
            "weeks": row.weeks,
            "days_per_week": row.days_per_week,
            "access": row.access,
            "description": row.description or "",
            "status": row.status,
            "schedule": [
                {"day": day.weekday, "routine_id": day.routine.key if day.routine else None} for day in days
            ],
            "routines": [
                {
                    "id": routine.key,
                    "name": routine.name,
                    "focus": routine.focus,
                    "estimated_minutes": routine.estimated_minutes,
                    "exercises": [routine_item_view(item) for item in routine.exercises],
                }
                for routine in row.routines
            ],
        }
    )


def featured_view(row: FeaturedItem) -> io.FeaturedEntry:
    return io.FeaturedEntry(
        id=row.id,
        slot=row.slot,
        item_id=row.item_key,
        start=row.start_on,
        end=row.end_on,
    )
