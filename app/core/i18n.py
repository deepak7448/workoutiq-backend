"""Accept-Language → `en` / `hi`, and picking a catalogue text in that language (ARCHITECTURE §14).

Hindi comes from the `i18n` column (`{"hi": {field: text}}`, loaded from fitzone-design/data/i18n/hi_IN); a
field the overlay doesn't have falls back to English. App UI copy is not served by the API.
"""

from typing import Any, Literal, cast

from babel import negotiate_locale

Language = Literal["en", "hi"]
SUPPORTED: list[str] = ["en", "hi"]


def language(accept_language: str | None) -> Language:
    """The supported language the caller prefers most: `hi-IN,hi;q=0.9,en;q=0.8` → hi; anything else → en.
    The header is ranked by its q values here; babel matches the tags (`hi-IN` → `hi`)."""
    preferred = [tag for quality, tag in ranked(accept_language or "") if quality > 0]
    match = negotiate_locale(preferred, SUPPORTED, sep="-")
    return cast(Language, match.lower()) if match else "en"


def ranked(header: str) -> list[tuple[float, str]]:
    """`(q, tag)` best first; equal q keeps the header's order. A q that isn't a number counts as 0."""
    entries = []
    for part in header.split(","):
        tag, _, params = part.strip().partition(";")
        name, _, value = params.strip().partition("=")
        try:
            quality = float(value) if name.strip() == "q" else 1.0
        except ValueError:
            quality = 0.0
        entries.append((quality, tag.strip()))
    return sorted(entries, key=lambda entry: -entry[0])


def localized(row: Any, lang: Language, *fields: str) -> dict[str, Any]:
    """`{field: text}` for `row` in `lang`, each field falling back to English on its own."""
    english = {field: getattr(row, field) for field in fields}
    if lang == "en":
        return english
    texts: dict[str, Any] = row.i18n.get(lang, {})
    return {field: texts.get(field, value) for field, value in english.items()}
