"""A new hard-coded setting fails here (user rule 2026-12-10): every module-level assignment with a number in
app/services and app/api is either a `configuration` key or listed in docs/CONFIGURATION.md as code, with its
reason."""

import ast
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
GUARDED = ("app/services", "app/api")
# A table row: | `NAME` | `app/….py` | code … | reason |
CODE_ROW = re.compile(r"^\| `(\w+)` \| `(app/[\w/]+\.py)` \| code")


def listed_as_code() -> set[tuple[str, str]]:
    text = (BACKEND / "docs" / "CONFIGURATION.md").read_text()
    return {(path, name) for name, path in (m.groups() for m in map(CODE_ROW.match, text.splitlines()) if m)}


def numeric_assignments(path: Path) -> set[str]:
    """Names assigned at module level whose value holds a number (bools aren't numbers here)."""
    names = set()
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value:
            targets, value = [node.target], node.value
        else:
            continue
        has_number = any(
            isinstance(n, ast.Constant) and type(n.value) in (int, float) for n in ast.walk(value)
        )
        if has_number:
            names |= {target.id for target in targets if isinstance(target, ast.Name)}
    return names


def test_every_number_in_services_and_api_is_audited() -> None:
    found = {
        (str(path.relative_to(BACKEND)), name)
        for folder in GUARDED
        for path in sorted((BACKEND / folder).rglob("*.py"))
        for name in numeric_assignments(path)
    }

    unlisted = found - listed_as_code()

    assert not unlisted, (
        f"{sorted(unlisted)}: a product setting goes in the configuration table (skill 'Configuration "
        "keys'); a security or protocol bound gets a 'code' row with its reason in docs/CONFIGURATION.md"
    )


def test_the_list_has_no_stale_rows() -> None:
    for path, name in listed_as_code():
        if path.startswith(GUARDED):
            assert name in numeric_assignments(BACKEND / path), f"{path} {name}: gone; delete its row"
