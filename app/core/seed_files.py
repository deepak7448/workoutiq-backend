import json
from pathlib import Path
from typing import Any


def read_seed_json(seed_dir: Path, name: str) -> Any:
    """Reads one `fitzone-design/data` file in place (it's never copied into the backend)."""
    return json.loads((seed_dir / name).read_text(encoding="utf-8"))
