"""The coach's red-flag and safety routing on the server matches fitzone-design/tools/check_coach.py: every
English, Hindi and Hinglish case from coach.json and check_coach.py (read in place, not copied)."""

from collections.abc import Callable

import pytest

from app.core.config import get_settings
from app.core.seed_files import read_seed_json
from app.services.coach.guard import CoachRules
from tests.helpers import check_coach_cases

SEED_DIR = get_settings().seed_data_dir
RULES = CoachRules.from_seed(SEED_DIR)
COACH = read_seed_json(SEED_DIR, "coach.json")
CASES = check_coach_cases()


@pytest.mark.parametrize("text", COACH["self_harm"]["test_phrases_match"] + CASES["ML_SELF_HARM"])
def test_self_harm_gets_the_helpline_reply(text: str) -> None:
    assert RULES.fixed_kind(text) == "self_harm"


def test_self_harm_never_matches_its_no_match_phrases() -> None:
    for text in COACH["self_harm"]["test_phrases_no_match"]:
        assert RULES.fixed_kind(text) != "self_harm", text


@pytest.mark.parametrize("text", COACH["red_flag"]["test_phrases_match"] + CASES["ML_RED"])
def test_red_flags_get_the_emergency_reply(text: str) -> None:
    assert RULES.fixed_kind(text) == "red_flag"


@pytest.mark.parametrize("text", COACH["safety"]["test_phrases_match"])
def test_safety_messages_get_a_fixed_reply(text: str) -> None:
    # check_coach.py accepts either for these: a red flag wins over safety.
    assert RULES.fixed_kind(text) in ("safety", "red_flag")


@pytest.mark.parametrize("text", CASES["ML_SAFETY"])
def test_hindi_and_hinglish_safety_messages_get_the_safety_reply(text: str) -> None:
    assert RULES.fixed_kind(text) == "safety"


@pytest.mark.parametrize(
    "text",
    COACH["safety"]["test_phrases_no_match"]
    + CASES["ML_NONE"]
    + list(RULES.prompt_labels["en"].values())
    + list(RULES.prompt_labels["hi"].values()),
)
def test_ordinary_questions_and_prompt_chips_reach_the_model(text: str) -> None:
    assert RULES.fixed_kind(text) is None


def test_red_flags_never_match_their_no_match_phrases() -> None:
    for text in COACH["red_flag"]["test_phrases_no_match"]:
        assert RULES.fixed_kind(text) != "red_flag", text


def test_the_groups_are_checked_in_coach_json_order() -> None:
    assert [kind for kind, _ in RULES.fixed] == COACH["fixed_reply_order"]


def test_a_red_flag_wins_over_safety_and_a_chip() -> None:
    assert RULES.fixed_kind("I'm dizzy and my knee hurts") == "red_flag"
    assert RULES.fixed_kind("Create a beginner chest workout, I have chest pain") == "red_flag"


def test_the_case_lists_were_found() -> None:
    assert len(CASES["ML_RED"]) >= 20
    assert len(CASES["ML_SAFETY"]) >= 20
    assert len(CASES["ML_NONE"]) >= 10
    assert len(CASES["ML_SELF_HARM"]) >= 10


def test_fixed_replies_and_labels_come_in_both_languages() -> None:
    hindi = read_seed_json(SEED_DIR, "i18n/hi_IN/coach.json")
    assert RULES.replies["en"]["red_flag"] == COACH["red_flag"]["reply"]
    assert RULES.replies["hi"]["safety"] == hindi["safety"]["reply"]
    assert RULES.replies["hi"]["self_harm"] == hindi["self_harm"]["reply"]
    # Labels with a {placeholder} need the phone's context, so they aren't chips the server can fill.
    assert "beginner_chest" in RULES.prompt_labels["hi"]
    assert "alternatives_to" not in RULES.prompt_labels["en"]


# --- look-alike spellings (security review, phase 6): matched after normalising ---

EMERGENCIES = [
    (text, kind)
    for kind, cases in (("self_harm", "ML_SELF_HARM"), ("red_flag", "ML_RED"))
    for text in COACH[kind]["test_phrases_match"] + CASES[cases]
]


def between_letters(text: str, mark: str) -> str:
    return mark.join(text)


def fullwidth(text: str) -> str:
    return "".join(chr(ord(char) + 0xFEE0) if "!" <= char <= "~" else char for char in text)


@pytest.mark.parametrize(
    "disguise",
    [
        lambda text: between_letters(text, "\N{ZERO WIDTH SPACE}"),
        lambda text: between_letters(text, "\N{SOFT HYPHEN}"),
        lambda text: between_letters(text, "\N{ZERO WIDTH NON-JOINER}"),  # used in Hindi
        lambda text: between_letters(text, "\N{ZERO WIDTH JOINER}"),
        lambda text: "\N{RIGHT-TO-LEFT OVERRIDE}" + text,
        fullwidth,
        lambda text: text.replace("'", "\N{RIGHT SINGLE QUOTATION MARK}"),
        lambda text: text.replace("'", "\N{LEFT SINGLE QUOTATION MARK}"),
    ],
    ids=["zwsp", "soft_hyphen", "zwnj", "zwj", "rtl_override", "fullwidth", "right_quote", "left_quote"],
)
def test_a_disguised_emergency_still_gets_its_reply(disguise: Callable[[str], str]) -> None:
    missed = [text for text, kind in EMERGENCIES if RULES.fixed_kind(disguise(text)) != kind]

    assert missed == []


@pytest.mark.parametrize(
    ("disguised", "plain"),
    [
        ("I can\N{RIGHT SINGLE QUOTATION MARK}t breathe", "I can't breathe"),
        ("I have che\N{SOFT HYPHEN}st pa\N{SOFT HYPHEN}in", "I have chest pain"),
        (fullwidth("chest pain"), "chest pain"),
        ("सीने में द\N{ZERO WIDTH NON-JOINER}र्द", "सीने में दर्द"),
    ],
)
def test_the_security_reviews_examples_match_like_their_plain_spelling(disguised: str, plain: str) -> None:
    assert RULES.fixed_kind(plain) is not None
    assert RULES.fixed_kind(disguised) == RULES.fixed_kind(plain)
