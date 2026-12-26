"""Admin catalogue bodies (API.md §19): exercises, mapping, muscles and groups, programs, foods, featured.
Responses are the admin's TypeScript types (src/shared/types/admin.ts, data.ts); inputs are its form
inputs (src/shared/lib/domain/content.ts), whose rules the service checks again."""

import datetime as dt
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.errors import invalid_field
from app.core.messages import FieldError
from app.core.pagination import AdminOffsetParams
from app.schemas.admin import FeaturedSlot, Order
from app.schemas.catalogue import (
    Difficulty,
    ExerciseMedia,
    ExerciseType,
    Key,
    MediaStatus,
    Muscle,
    MuscleGroup,
    Program,
    Routine,
    RoutineExercise,
    SearchText,
)
from app.schemas.errors import ErrorBody
from app.schemas.errors import FieldError as FieldProblem
from app.schemas.workouts import NO_NUL

ContentStatus = Literal["draft", "published"]
# Free text without NUL (Postgres refuses it), each as long as its column's CHECK allows (DATA_MODEL), so a
# long value is a 422 on its field, never a 500.
Text = Annotated[str, Field(max_length=600, pattern=NO_NUL)]
ShortText = Annotated[str, Field(max_length=120, pattern=NO_NUL)]
Text80 = Annotated[str, Field(max_length=80, pattern=NO_NUL)]
Text60 = Annotated[str, Field(max_length=60, pattern=NO_NUL)]
Text40 = Annotated[str, Field(max_length=40, pattern=NO_NUL)]
TextList = Annotated[list[Text], Field(max_length=20)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- exercises ---


class AdminExercise(BaseModel):
    id: str
    name: str
    slug: str
    category: str
    description: str
    difficulty: Difficulty
    exercise_type: ExerciseType
    equipment_ids: list[str]
    equipment_match: Literal["all", "any"]
    unlisted_equipment: str | None
    starting_position: str
    movement_steps: list[str]
    breathing: str
    common_mistakes: list[str]
    safety: list[str]
    recommended_sets: str
    recommended_reps: str
    recommended_rest: str
    thumbnail: str | None  # null until public media links (phase 11)
    media: ExerciseMedia
    media_status: MediaStatus
    status: ContentStatus
    updated: dt.date | None
    updated_by: uuid.UUID | None


class ExerciseInput(Input):
    """A draft needs a name, slug, category, difficulty and type (the last two: columns that are never
    empty); publishing, or saving a published exercise, checks everything."""

    name: ShortText
    slug: Annotated[str, Field(max_length=80)]
    category: ShortText
    description: Text = ""
    difficulty: Difficulty | Literal[""] = ""
    exercise_type: ExerciseType | Literal[""] = ""
    equipment_ids: Annotated[list[Key], Field(max_length=20)] = []
    equipment_match: Literal["all", "any"] = "all"
    unlisted_equipment: ShortText = ""
    starting_position: Text = ""
    movement_steps: TextList = []
    breathing: Text = ""
    common_mistakes: TextList = []
    safety: TextList = []
    recommended_sets: Text40 = ""
    recommended_reps: Text40 = ""
    recommended_rest: Text40 = ""


class ProgramUse(BaseModel):
    id: str
    name: str
    status: ContentStatus
    routines: list[str]


class FeaturedEntry(BaseModel):
    id: uuid.UUID
    slot: FeaturedSlot
    item_id: str
    start: dt.date
    end: dt.date


class FeaturedRow(FeaturedEntry):
    """A featured entry as the admin's list shows it."""

    item_name: str


class ExerciseUsage(BaseModel):
    programs: list[ProgramUse]
    # People's own routines using it: a count, their names are personal.
    custom: int
    any: bool
    featured: FeaturedEntry | None  # live or scheduled


# --- the list screens' queries (filters as the admin's controls, sorts as its sortable columns) ---


class ExerciseFilters(BaseModel):
    """The Exercises screen's filters and sort; also what its CSV export takes."""

    q: SearchText | None = None  # part of the name
    category: Key | None = None
    equipment: Key | None = None
    difficulty: Difficulty | None = None
    type: ExerciseType | None = None
    status: ContentStatus | None = None
    muscle: Key | None = None  # those mapping it, primary or secondary
    sort: Literal["name", "category", "difficulty", "status", "updated"] = "name"
    order: Order = "asc"


class ExerciseList(AdminOffsetParams, ExerciseFilters):
    pass


class MuscleList(AdminOffsetParams):
    q: SearchText | None = None  # part of the name or the common name
    group: Key | None = None


class ProgramList(AdminOffsetParams):
    q: SearchText | None = None
    level: Difficulty | None = None
    access: Literal["free", "premium"] | None = None
    status: ContentStatus | None = None
    sort: Literal["name", "days", "level", "access", "routines", "status"] = "name"
    order: Order = "asc"


class FoodList(AdminOffsetParams):
    q: SearchText | None = None
    category: Key | None = None
    diet: Literal["veg", "vegan", "egg", "non_veg"] | None = None
    sort: Literal["name", "category", "kcal", "protein", "carbs", "fat"] = "name"
    order: Order = "asc"


class FeaturedList(AdminOffsetParams):
    slot: FeaturedSlot | None = None
    item_id: Key | None = None  # with `slot`: "is this item featured?"


# --- list summaries (the stat tiles over each list) ---


class ExercisesSummary(BaseModel):
    total: int
    published: int
    draft: int
    media_pending: int  # neither an image nor a video yet


class ProgramsSummary(BaseModel):
    total: int
    published: int
    draft: int
    premium: int


class FoodsSummary(BaseModel):
    total: int
    # Foods with each diet tag (a food can have several).
    veg: int
    vegan: int
    egg: int
    non_veg: int


# --- exercises: bulk actions and CSV import ---

BULK_MAX_IDS = 100


class BulkRequest(Input):
    action: Literal["publish", "unpublish", "delete"]
    ids: Annotated[list[Key], Field(min_length=1, max_length=BULK_MAX_IDS)]

    @field_validator("ids")
    @classmethod
    def each_once(cls, ids: list[str]) -> list[str]:
        if len(set(ids)) != len(ids):
            raise invalid_field(FieldError.FIELD_INVALID)
        return ids


class BulkOutcome(BaseModel):
    id: str
    result: Literal["done", "blocked"]
    # Blocked: what the single action would have answered (`conflict` with `details.reason`, `not_found`,
    # `validation_failed` with `fields`); `request_id` is null.
    error: ErrorBody | None


class BulkResult(BaseModel):
    results: list[BulkOutcome]  # in the order of `ids`


class ImportCounts(BaseModel):
    create: int
    update: int
    unchanged: int
    error: int


class ImportRow(BaseModel):
    row: int  # the line in the file (the header is line 1)
    id: str | None  # the exercise it updates; null for a new one
    name: str
    action: Literal["create", "update", "unchanged", "error"]
    fields: dict[str, FieldProblem]  # `error`: what is wrong, by column (`movement_steps[1]`, `id`)


class ImportPreview(BaseModel):
    # Null when any row has an error: fix the file and send it again.
    token: str | None
    expires_at: dt.datetime | None
    counts: ImportCounts
    rows: list[ImportRow]


# --- mapping ---


class Mapping(Input):
    primary: Annotated[list[Key], Field(max_length=30)]
    secondary: Annotated[list[Key], Field(max_length=30)]


class MuscleRef(BaseModel):
    id: str
    display_name: str


class MuscleExercises(BaseModel):
    muscle: MuscleRef
    exercise_ids: list[str]


# --- muscles and groups ---


class MuscleInput(Input):
    display_name: ShortText
    common_name: ShortText
    group: Key
    location: Text
    primary_function: Text
    secondary_function: Text = ""
    related: Annotated[list[Key], Field(max_length=20)] = []


class AdminMuscle(Muscle):
    updated_at: dt.datetime  # its last change (the admin's "Last updated")


class AdminMuscleGroup(MuscleGroup):
    custom: bool  # made in the admin; the spec §6 groups are not
    muscles: int  # how many muscles are in it (only an empty custom group can be deleted)


class NewGroup(Input):
    name: Text40  # also the group's `group_word` (40 characters)
    order: Annotated[int, Field(ge=0, le=999)]


class GroupName(Input):
    name: Text60


class MuscleSummary(BaseModel):
    exercises: int


# --- programs ---


class AdminRoutineExercise(RoutineExercise):
    """With the exercise's name and status, so the program editor names every saved row."""

    name: str
    status: ContentStatus


class AdminRoutine(Routine):
    exercises: list[AdminRoutineExercise]  # type: ignore[assignment]  # narrower rows, same field


class AdminProgram(Program):
    status: ContentStatus
    routines: list[AdminRoutine]  # type: ignore[assignment]


class RoutineExerciseInput(Input):
    exercise_id: Key
    sets: int
    reps: Annotated[str, Field(max_length=60, pattern=NO_NUL)]
    rest_s: int
    notes: ShortText | None = None
    # Read-only (AdminRoutineExercise): the admin saves the program as it read it; these are ignored.
    name: ShortText | None = None
    status: ContentStatus | None = None


class RoutineInput(Input):
    # Unique across every program and never reused: logged workouts keep it. Null for a new routine: the
    # server makes `{program}_r{n}`.
    id: Key | None = None
    name: Text80
    focus: Text60 = ""
    exercises: Annotated[list[RoutineExerciseInput], Field(max_length=30)]
    # The admin sends back what it was shown; the server works it out again from the sets and rests.
    estimated_minutes: int | None = None


class ScheduleInput(Input):
    day: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    # The day's routine by id, or by its place in `routines` (a new routine has no id yet); neither = rest
    # day.
    routine_id: Key | None = None
    routine_index: Annotated[int, Field(ge=0)] | None = None


class ProgramInput(Input):
    name: Text80
    category_id: Key
    level: Difficulty | Literal[""]
    weeks: int | None = None
    days_per_week: int
    access: Literal["free", "premium"]
    description: Text = ""
    schedule: Annotated[list[ScheduleInput], Field(max_length=7)]
    routines: Annotated[list[RoutineInput], Field(max_length=7)]


# --- foods ---


class PortionInput(Input):
    id: Key | None = None
    label: Text80
    grams: float
    approx: bool = False
    basis: ShortText = "admin"
    flag: ShortText | None = None


class FoodInput(Input):
    display_name: Text80
    category: ShortText
    state: ShortText
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float
    portions: Annotated[list[PortionInput], Field(max_length=12)]
    diet_tags: Annotated[list[Literal["veg", "vegan", "egg", "non_veg"]], Field(max_length=4)]
    source: Text


# --- featured ---


class FeaturedInput(Input):
    slot: FeaturedSlot
    item_id: Key
    start: dt.date
    end: dt.date


class FeaturedRestore(FeaturedInput):
    """The removed entry as `featured.delete` answered it; the body's `id` is ignored (the path has it)."""

    id: uuid.UUID | None = None
