"""Writes docs/messages.md from app/core/messages.py: `make messages`. A test keeps the file up to date."""

from pathlib import Path

from app.core.messages import ERRORS, FIELD_TEXT

DOC = Path(__file__).resolve().parents[1] / "docs" / "messages.md"


def render() -> str:
    lines = [
        "# Messages",
        "",
        "Generated from `app/core/messages.py` by `make messages`; don't edit by hand. The master English",
        "wording for content-curator: the API sends only the key, the apps show their copy. `{name}` is",
        "filled from the error's `params`.",
        "",
        "## Error codes (`message_key` = `errors.<code>`)",
        "",
        "| Code | HTTP | English |",
        "|---|---|---|",
        *(f"| `{code}` | {info.status} | {info.text} |" for code, info in ERRORS.items()),
        "",
        "## Field keys (`fields[path].key` = `errors.<key>`)",
        "",
        "| Key | English |",
        "|---|---|",
        *(f"| `{key}` | {text} |" for key, text in FIELD_TEXT.items()),
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    DOC.write_text(render())
