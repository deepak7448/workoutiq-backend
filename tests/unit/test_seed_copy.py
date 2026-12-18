"""seed_data/ is a copy of fitzone-design/data (scripts/sync_seed.py): it must not drift from the source."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "sync_seed.py"
spec = importlib.util.spec_from_file_location("sync_seed", SCRIPT)
assert spec
assert spec.loader
sync_seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_seed)


@pytest.mark.skipif(not sync_seed.SOURCE.is_dir(), reason="fitzone-design/data is not next to the backend")
def test_seed_copy_matches_the_source() -> None:
    assert sync_seed.differences() == [], "run `make seed-sync`"
