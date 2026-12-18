import json
from pathlib import Path
from typing import Any


def read_seed_json(seed_dir: Path, name: str) -> Any:
    """Reads one seed file from `seed_data/`, the backend's copy of `fitzone-design/data`."""
    return json.loads((seed_dir / name).read_text(encoding="utf-8"))
