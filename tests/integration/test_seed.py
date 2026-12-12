"""The seed loader (BUILD_PLAN phase 2, DATA_MODEL §17): counts equal the files, a re-run changes nothing,
admin edits are kept, a bad file writes nothing, and `--with-demo` stays out of prod."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, text, update

from app.core.config import Settings
from app.models.auth import User
from app.models.catalogue import (
    AnatomicalMuscle,
    AnatomyMesh,
    Equipment,
    Exercise,
    ExerciseMedia,
    ExerciseMuscle,
    MuscleGroup,
    WorkoutCategory,
)
from app.models.nutrition import NutritionFood
from app.models.programs import WorkoutPlan
from app.repositories.catalogue import catalog_version
from app.seed.__main__ import seed
from app.seed.load import DEMO_EMAIL, load_catalogue
from app.seed.read import SeedData, read_seed
from app.seed.report import Report, SeedError
from tests.conftest import Api

pytestmark = pytest.mark.integration


async def load(api: Api, data: SeedData) -> Report:
    async with api.app.state.engine.begin() as conn:
        return await load_catalogue(conn, data)


async def count(api: Api, model: Any) -> int:
    async with api.db() as db:
        return await db.scalar(select(func.count()).select_from(model)) or 0


def data_copy(settings: Settings, tmp_path: Path) -> Path:
    """A throwaway copy of fitzone-design/data for one broken-file test (the real files stay untouched)."""
    copy = tmp_path / "data"
    shutil.copytree(settings.seed_data_dir, copy)
    return copy


def edit_json(path: Path, change: Any) -> None:
    content = json.loads(path.read_text())
    change(content)
    path.write_text(json.dumps(content))


async def test_counts_equal_the_files(catalog_api: Api, seed_data: SeedData) -> None:
    expected = {
        MuscleGroup: len(seed_data.groups),
        AnatomicalMuscle: len(seed_data.muscles),
        Equipment: len(seed_data.equipment),
        WorkoutCategory: len(seed_data.categories),
        Exercise: len(seed_data.exercises),
        ExerciseMuscle: len(seed_data.exercise_muscles),
        WorkoutPlan: len(seed_data.programs),
        NutritionFood: len(seed_data.foods),
        AnatomyMesh: sum(len(model.structures) for model in seed_data.anatomy_models),
        # Two pending slots per exercise: no invented media.
        ExerciseMedia: 2 * len(seed_data.exercises),
    }
    for model, number in expected.items():
        assert await count(catalog_api, model) == number, model.__tablename__
    async with catalog_api.db() as db:
        assert set(await db.scalars(select(ExerciseMedia.status))) == {"pending"}


async def test_a_second_run_changes_nothing(catalog_api: Api, seed_data: SeedData) -> None:
    report = await load(catalog_api, seed_data)

    assert (report.total.inserted, report.total.updated, report.total.removed) == (0, 0, 0)
    assert report.catalog_version is None  # no change, no new version
    assert report.lines()[-1] == "0 inserted, 0 updated, 0 removed"


async def test_a_change_bumps_the_catalog_version(catalog_api: Api, seed_data: SeedData) -> None:
    async with catalog_api.db() as db:
        before, _ = await catalog_version(db)
        await db.execute(update(Equipment).where(Equipment.key == "barbell").values(display_name="Changed"))
        await db.commit()

    report = await load(catalog_api, seed_data)

    assert report.tables["equipment"].updated == 1
    assert report.catalog_version == before + 1


async def test_an_admin_edit_is_kept(catalog_api: Api, seed_data: SeedData) -> None:
    async with catalog_api.db() as db:
        editor = User(email="editor@example.com")
        db.add(editor)
        await db.flush()
        await db.execute(
            update(Exercise)
            .where(Exercise.key == "flat_bench_press")
            .values(name="Bench press (edited)", updated_by=editor.id, admin_edited_at=func.now())
        )
        await db.execute(
            text(
                "DELETE FROM exercise_muscles WHERE exercise_id = (SELECT id FROM exercises WHERE key = :key)"
            ),
            {"key": "flat_bench_press"},
        )
        await db.commit()

    report = await load(catalog_api, seed_data)

    assert report.kept_admin_edits == ["exercises/flat_bench_press"]
    async with catalog_api.db() as db:
        exercise = await db.scalar(select(Exercise).where(Exercise.key == "flat_bench_press"))
        assert exercise is not None
        assert exercise.name == "Bench press (edited)"
        mappings = await db.scalar(
            select(func.count()).select_from(ExerciseMuscle).where(ExerciseMuscle.exercise_id == exercise.id)
        )
        assert mappings == 0  # the admin's mapping is kept too


async def test_hindi_overlays_fill_i18n(catalog_api: Api) -> None:
    async with catalog_api.db() as db:
        exercise = await db.scalar(select(Exercise).where(Exercise.key == "flat_bench_press"))

    assert exercise is not None
    assert exercise.i18n["hi"]["name"] != exercise.name
    assert len(exercise.i18n["hi"]["movement_steps"]) == len(exercise.movement_steps)
    assert "recommended_sets" not in exercise.i18n["hi"]  # numbers stay English


async def test_a_child_row_gone_from_the_files_is_removed(
    catalog_api: Api, settings: Settings, tmp_path: Path
) -> None:
    copy = data_copy(settings, tmp_path)
    secondary = next(
        index
        for index, row in enumerate(json.loads((copy / "exercise_muscles.json").read_text()))
        if row["role"] == "secondary"
    )
    edit_json(copy / "exercise_muscles.json", lambda rows: rows.pop(secondary))
    before = await count(catalog_api, ExerciseMuscle)

    report = await load(catalog_api, read_seed(copy))

    assert report.tables["exercise_muscles"].removed == 1
    assert await count(catalog_api, ExerciseMuscle) == before - 1


async def test_a_catalogue_row_gone_from_the_files_is_reported_not_deleted(
    catalog_api: Api, settings: Settings, tmp_path: Path
) -> None:
    copy = data_copy(settings, tmp_path)
    edit_json(copy / "equipment.json", lambda rows: rows.pop())
    edit_json(copy / "i18n/hi_IN/equipment.json", lambda rows: rows.pop())
    dropped = json.loads((settings.seed_data_dir / "equipment.json").read_text())[-1]["id"]
    edit_json(
        copy / "exercises.json",
        lambda rows: [
            row.update(equipment_ids=[e for e in row["equipment_ids"] if e != dropped]) for row in rows
        ],
    )

    report = await load(catalog_api, read_seed(copy))

    assert report.not_in_files == {"equipment": [dropped]}
    async with catalog_api.db() as db:
        assert await db.scalar(select(Equipment.id).where(Equipment.key == dropped))


async def test_a_bad_reference_writes_nothing(api: Api, settings: Settings, tmp_path: Path) -> None:
    copy = data_copy(settings, tmp_path)
    edit_json(copy / "exercise_muscles.json", lambda rows: rows[0].update(muscle_id="no_such_muscle"))
    first = json.loads((copy / "exercise_muscles.json").read_text())[0]
    before = await count(api, ExerciseMuscle)

    with pytest.raises(SeedError) as error:
        await seed(settings.model_copy(update={"seed_data_dir": copy}))

    owner = f"{first['exercise_id']}/no_such_muscle"
    assert f"exercise_muscles.json[{owner}].muscle_id: unknown id 'no_such_muscle'" in error.value.problems
    assert await count(api, ExerciseMuscle) == before


async def test_a_value_over_the_limit_names_its_file_and_id(settings: Settings, tmp_path: Path) -> None:
    copy = data_copy(settings, tmp_path)
    edit_json(copy / "exercises.json", lambda rows: rows[0].update(name="x" * 81))

    with pytest.raises(SeedError) as error:
        read_seed(copy)

    assert any(
        problem.startswith("exercises.json[flat_bench_press].name:") for problem in error.value.problems
    )


def overlay_name_too_long(rows: Any) -> None:
    rows[0].update(id="flat_bench_press", name="x" * 81)


def overlay_unknown_portion(content: Any) -> None:
    content["foods"][0].update(id="paneer")
    content["foods"][0]["portions"][0].update(id="no_such")


@pytest.mark.parametrize(
    ("file", "change", "problem"),
    [
        (
            "exercises.json",
            overlay_name_too_long,
            "i18n/hi_IN/exercises.json[flat_bench_press].name: String should have at most 80 characters",
        ),
        (
            "foods.json",
            overlay_unknown_portion,
            "i18n/hi_IN/foods.json[paneer].portions.id: unknown id 'no_such'",
        ),
    ],
)
async def test_a_bad_hindi_overlay_names_its_file_and_id(
    settings: Settings, tmp_path: Path, file: str, change: Any, problem: str
) -> None:
    copy = data_copy(settings, tmp_path)
    edit_json(copy / "i18n" / "hi_IN" / file, change)

    with pytest.raises(SeedError) as error:
        read_seed(copy)

    assert problem in error.value.problems


async def test_invented_media_is_refused(settings: Settings, tmp_path: Path) -> None:
    copy = data_copy(settings, tmp_path)
    edit_json(
        copy / "exercises.json", lambda rows: rows[0].update(media={"video": "https://example.com/v.mp4"})
    )

    with pytest.raises(SeedError):
        read_seed(copy)


async def test_with_demo_is_refused_in_prod(settings: Settings) -> None:
    prod = settings.model_copy(update={"env": "prod", "demo_password": "a-long-demo-password-1"})

    with pytest.raises(SeedError) as error:
        await seed(prod, with_demo=True)

    assert error.value.problems == ["--with-demo is refused when ENV=prod"]


@pytest.mark.parametrize("env", ["dev", "staging"])
async def test_with_demo_makes_the_account_once(api: Api, settings: Settings, env: str) -> None:
    allowed = settings.model_copy(update={"env": env, "demo_password": "a-long-demo-password-1"})

    _, made = await seed(allowed, with_demo=True)
    _, made_again = await seed(allowed, with_demo=True)

    assert (made, made_again) == (True, False)
    async with api.db() as db:
        demo = await db.scalar(select(User).where(User.email == DEMO_EMAIL))
        assert demo is not None
        assert demo.email_verified_at is not None


async def test_with_demo_needs_a_password(settings: Settings) -> None:
    with pytest.raises(SeedError):
        await seed(settings.model_copy(update={"demo_password": None}), with_demo=True)
