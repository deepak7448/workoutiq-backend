"""Accept-Language → `en` / `hi`, and picking a catalogue text in that language (ARCHITECTURE §14).

Hindi comes from the `i18n` column (`{"hi": {field: text}}`, loaded from fitzone-design/data/i18n/hi_IN); a
field the overlay doesn't have falls back to English. App UI copy is not served by the API.
"""

from typing import Any, Literal

Language = Literal["en", "hi"]
SUPPORTED: tuple[Language, ...] = ("en", "hi")


def language(accept_language: str | None) -> Language:
    """The supported language the caller prefers most: `hi-IN,hi;q=0.9,en;q=0.8` → hi; anything else → en."""
    best: tuple[float, Language] = (0.0, "en")
    for part in (accept_language or "").split(","):
        tag, _, params = part.strip().partition(";")
        primary = tag.split("-")[0].strip().lower()
        if primary not in SUPPORTED:
            continue
        quality = quality_of(params)
        if quality > best[0]:
            best = (quality, "hi" if primary == "hi" else "en")
    return best[1]


def quality_of(params: str) -> float:
    name, _, value = params.strip().partition("=")
    if name.strip() != "q":
        return 1.0
    try:
        return float(value)
    except ValueError:
        return 0.0


def localized(row: Any, lang: Language, *fields: str) -> dict[str, Any]:
    """`{field: text}` for `row` in `lang`, each field falling back to English on its own."""
    english = {field: getattr(row, field) for field in fields}
    if lang == "en":
        return english
    texts: dict[str, Any] = row.i18n.get(lang, {})
    return {field: texts.get(field, value) for field, value in english.items()}
