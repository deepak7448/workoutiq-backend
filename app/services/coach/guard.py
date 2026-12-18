"""coach.json, read once at startup from seed_data/ (a copy of fitzone-design/data): the fixed-reply groups
(self_harm, red_flag, safety, checked in `fixed_reply_order`) with their patterns and replies
(ARCHITECTURE §16 step 3), and the suggested prompts' labels. Hindi replies and labels come from the
`i18n/hi_IN/coach.json` overlay."""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from app.core.i18n import Language
from app.core.seed_files import read_seed_json
from app.models.coach import FIXED_KINDS

# A coach.json fixed-reply group id; saved as the messages' `kind`.
FixedKind = str
CURLY_APOSTROPHES = str.maketrans({"\u2018": "'", "\u2019": "'"})


def normalized(text: str) -> str:
    """So a look-alike spelling can't slip past a pattern: fullwidth letters become plain (NFKC), invisible
    format characters (zero-width spaces and joiners, soft hyphens, direction marks) go, and curly
    apostrophes become straight ones. Patterns get the same treatment, so both sides match."""
    text = unicodedata.normalize("NFKC", text).translate(CURLY_APOSTROPHES)
    return "".join(char for char in text if unicodedata.category(char) != "Cf")


def compiled(patterns: list[str]) -> list[re.Pattern[str]]:
    # Case-insensitive, as tools/check_coach.py matches them.
    return [re.compile(normalized(pattern), re.IGNORECASE) for pattern in patterns]


def labels(prompts: list[dict[str, Any]]) -> dict[str, str]:
    # A label with a {placeholder} needs the phone's context (an exercise, a muscle): the phone sends its
    # filled-in text as `message` instead.
    return {prompt["id"]: prompt["label"] for prompt in prompts if "{" not in prompt["label"]}


@dataclass(frozen=True)
class CoachRules:
    fixed: list[tuple[FixedKind, list[re.Pattern[str]]]]  # in coach.json `fixed_reply_order`
    replies: dict[Language, dict[FixedKind, str]]
    prompt_labels: dict[Language, dict[str, str]]

    @classmethod
    def from_seed(cls, seed_dir: Path) -> Self:
        english = read_seed_json(seed_dir, "coach.json")
        hindi = read_seed_json(seed_dir, "i18n/hi_IN/coach.json")
        order: list[FixedKind] = english["fixed_reply_order"]
        # Each group is saved as a message kind, which the database CHECK lists.
        unknown = set(order) - set(FIXED_KINDS)
        if unknown:
            raise ValueError(f"coach.json fixed_reply_order has groups the server doesn't know: {unknown}")
        return cls(
            fixed=[(kind, compiled(english[kind]["patterns"])) for kind in order],
            replies={
                "en": {kind: english[kind]["reply"] for kind in order},
                "hi": {kind: hindi[kind]["reply"] for kind in order},
            },
            prompt_labels={"en": labels(english["prompts"]), "hi": labels(hindi["prompts"])},
        )

    def fixed_kind(self, text: str) -> FixedKind | None:
        """The first group in `fixed_reply_order` that matches: a message with both a self-harm and a
        chest-pain phrase gets the self-harm reply (coach.json `order_of_checks`)."""
        text = normalized(text)
        for kind, patterns in self.fixed:
            if any(pattern.search(text) for pattern in patterns):
                return kind
        return None
