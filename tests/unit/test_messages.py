"""app/core/messages.py is the one list of error codes and field keys: every member is used, no code is
written as a plain string elsewhere, API.md §2 lists exactly these, and docs/messages.md is current."""

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

from app.core.messages import ERRORS, FIELD_TEXT, ErrorCode, FieldError
from scripts.messages_doc import DOC, render

pytestmark = pytest.mark.unit

BACKEND = Path(__file__).resolve().parents[2]
MESSAGES_FILE = BACKEND / "app" / "core" / "messages.py"
ENUMS = {"ErrorCode": ErrorCode, "FieldError": FieldError}


def app_trees() -> list[ast.Module]:
    files = (file for file in (BACKEND / "app").rglob("*.py") if file != MESSAGES_FILE)
    return [ast.parse(file.read_text()) for file in files]


def member_uses() -> Counter[str]:
    """`ErrorCode.X` / `FieldError.X` references in app/, outside messages.py."""
    uses: Counter[str] = Counter()
    for tree in app_trees():
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in ENUMS
            ):
                uses[f"{node.value.id}.{node.attr}"] += 1
    return uses


def test_every_member_has_its_wording() -> None:
    assert set(ERRORS) == set(ErrorCode)
    assert set(FIELD_TEXT) == set(FieldError)


def test_every_member_is_used() -> None:
    uses = member_uses()
    members = {f"{name}.{member.name}" for name, enum in ENUMS.items() for member in enum}

    assert members - set(uses) == set(), "unused: delete them or raise them"
    assert set(uses) - members == set(), "not a member"


def test_no_code_is_written_as_a_plain_string() -> None:
    values = {member.value for enum in ENUMS.values() for member in enum}
    literals = {
        node.value
        for tree in app_trees()
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }

    assert literals & values == set(), "use ErrorCode / FieldError"


def api_md_section_2() -> str:
    text = (BACKEND / "docs" / "API.md").read_text()
    start = text.index("\n## 2. ")
    return text[start : text.index("\n## 3. ", start)]


def test_api_md_lists_exactly_the_error_codes() -> None:
    documented = set(re.findall(r"^\| (\d{3}) \| `([a-z_]+)` \|", api_md_section_2(), re.MULTILINE))

    assert documented == {(str(info.status), code.value) for code, info in ERRORS.items()}


def test_api_md_lists_exactly_the_field_keys() -> None:
    documented = set(re.findall(r"^\| `errors\.([a-z_0-9]+)` \|", api_md_section_2(), re.MULTILINE))

    assert documented == {key.value for key in FieldError}


def test_messages_doc_is_current() -> None:
    assert DOC.read_text() == render(), "run `make messages`"
