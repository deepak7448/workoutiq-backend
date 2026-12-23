"""Copies the seed files the server reads (FILES) from fitzone-design/data into seed_data/.
fitzone-design/data stays the source: change a file there, then run `make seed-sync`.

uv run python scripts/sync_seed.py           copy, and remove any other file in seed_data/
uv run python scripts/sync_seed.py --check   only report differences (exit 1 if any)
"""

import shutil
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SOURCE = BACKEND.parent / "fitzone-design" / "data"
COPY = BACKEND / "seed_data"
# `make seed` loads the catalogue (app/seed/read.py); the server reads the rest at startup.
CATALOGUE = [
    "equipment",
    "exercises",
    "foods",
    "muscle_groups",
    "muscles",
    "programs",
    "workout_categories",
]
FILES = sorted(
    [f"{name}.json" for name in CATALOGUE]
    + ["exercise_muscles.json", "subscription.json", "demo.json", "admin_demo.json"]
    + ["progress.json", "copy_profile.json", "coach.json"]
)


def json_files(root: Path) -> dict[str, Path]:
    """Every JSON file under root, by its path from root."""
    return {p.relative_to(root).as_posix(): p for p in sorted(root.rglob("*.json"))}


def differences(source: Path = SOURCE, copy: Path = COPY) -> list[str]:
    """What differs between the source and the copy, one line each; empty when they match."""
    wanted, have = {name: source / name for name in FILES}, json_files(copy)
    out = [f"missing: {name}" for name in wanted.keys() - have.keys()]
    out += [f"not used by the server: {name}" for name in have.keys() - wanted.keys()]
    same = wanted.keys() & have.keys()
    out += [f"changed: {n}" for n in same if wanted[n].read_bytes() != have[n].read_bytes()]
    return sorted(out)


def sync() -> None:
    wanted, have = {name: SOURCE / name for name in FILES}, json_files(COPY)
    for name in have.keys() - wanted.keys():
        have[name].unlink()
    # Folders the removed files leave empty (deepest first), e.g. the old i18n/hi_IN.
    for folder in sorted((p for p in COPY.rglob("*") if p.is_dir()), reverse=True):
        if not any(folder.iterdir()):
            folder.rmdir()
    for name, path in wanted.items():
        target = COPY / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    print(f"{len(wanted)} files copied to {COPY.relative_to(BACKEND)}/")


def main() -> int:
    if not SOURCE.is_dir():
        print(f"{SOURCE} not found", file=sys.stderr)
        return 1
    if "--check" not in sys.argv[1:]:
        sync()
        return 0
    problems = differences()
    for line in problems:
        print(line)
    print("seed_data matches fitzone-design/data" if not problems else "run `make seed-sync`")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
