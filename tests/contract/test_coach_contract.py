"""Phase 6, the AI coach (API.md §2, §13, §20): the event stream, error bodies and `prompt_id`s against what
API.md and coach.json promise, and against the phone's coach today. The phone has no coach client yet: its
coach screen answers from local rules as labelled sample answers (coach_engine.dart), so phone gaps are
strict xfails naming the owner."""

import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import Response
from sqlalchemy import text

from app.models.configuration import ConfigKey
from tests.conftest import Api
from tests.contract.test_docs_drift import API_MD, section
from tests.contract.test_error_bodies import assert_error
from tests.helpers import coach_chat, save_config, signed_in, sse_events
from tests.integration.test_coach import COACH_DEFAULTS, QUESTION, BrokenAI

pytestmark = pytest.mark.contract

WORKSPACE = Path(__file__).resolve().parents[3]
SEED_COACH = json.loads((WORKSPACE / "fitzone-design" / "data" / "coach.json").read_text())
SEED_COACH_HI = json.loads(
    (WORKSPACE / "fitzone-design" / "data" / "i18n" / "hi_IN" / "coach.json").read_text()
)
PHONE = WORKSPACE / "workoutiq-mobile"
PHONE_LOCALE = json.loads((PHONE / "assets" / "locales" / "en_US.json").read_text())
PHONE_COACH = json.loads((PHONE / "assets" / "data" / "coach.json").read_text())
PHONE_ENGINE = (PHONE / "lib/app/modules/coach/controllers/coach_engine.dart").read_text()

COACH_API = section(API_MD, "13")
CONVERSATIONS = "/api/v1/ai-coach/conversations"
BUDGET = {"budget": COACH_DEFAULTS["monthly_budget_inr"]}
FIXED_PHRASES = {kind: SEED_COACH[kind]["test_phrases_match"][0] for kind in ("red_flag", "safety")}


def documented_events() -> dict[str, set[str]]:
    """`event: meta {conversation_id, message_id}` in the §13 chat row → {"meta": {...}, …}."""
    found = re.findall(r"`event: (\w+) \{([^}]*)\}`", COACH_API)
    return {name: set(re.findall(r"\w+", fields)) for name, fields in found}


def documented_prompt_ids(text_before: str) -> set[str]:
    """The backticked ids in the first `(…)` after `text_before` in §13."""
    start = COACH_API.index(text_before)
    listed = COACH_API[COACH_API.index("(", start) : COACH_API.index(")", start)]
    return set(re.findall(r"`(\w+)`", listed))


def prompt_ids(coach: dict[str, Any], *, placeholder: bool) -> set[str]:
    return {prompt["id"] for prompt in coach["prompts"] if ("{" in prompt["label"]) == placeholder}


async def messages_of(api: Api, headers: dict[str, str], conversation_id: str) -> list[dict[str, Any]]:
    response = await api.client.get(f"{CONVERSATIONS}/{conversation_id}/messages", headers=headers)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def assert_documented_stream(response: Response, last: str) -> list[tuple[str, dict[str, Any]]]:
    """meta, one or more deltas, then `last`, each with exactly the fields API.md §13 lists."""
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = sse_events(response.text)
    names = [name for name, _ in events]
    assert names[0] == "meta"
    assert names[-1] == last
    assert set(names[1:-1]) == {"delta"}
    documented = documented_events()
    for name, data in events:
        assert set(data) == documented[name], name
    uuid.UUID(events[0][1]["conversation_id"])
    uuid.UUID(events[0][1]["message_id"])
    return events


# --- the event stream ---


def test_api_md_documents_the_four_events() -> None:
    assert documented_events() == {
        "meta": {"conversation_id", "message_id"},
        "delta": {"text"},
        "done": {"kind", "tokens"},
        "error": {"code"},
    }


@pytest.mark.parametrize(
    ("message", "kind"),
    [(QUESTION, "model"), (FIXED_PHRASES["red_flag"], "red_flag"), (FIXED_PHRASES["safety"], "safety")],
    ids=["model", "red_flag", "safety"],
)
async def test_each_answer_streams_the_documented_events_and_is_stored_as_sent(
    api: Api, premium: None, message: str, kind: str
) -> None:
    headers = await signed_in(api)

    events = assert_documented_stream(await coach_chat(api.client, headers, message=message), "done")
    meta, done = events[0][1], events[-1][1]
    answer = "".join(data["text"] for name, data in events if name == "delta")
    stored = await messages_of(api, headers, meta["conversation_id"])

    assert done["kind"] == kind
    assert isinstance(done["tokens"], int)
    assert (done["tokens"] > 0) == (kind == "model")
    # The history read (newest first) gives back what was streamed, under the streamed message_id.
    assert [(m["role"], m["kind"], m["content"]) for m in stored] == [
        ("assistant", kind, answer),
        ("user", kind, message),
    ]
    assert stored[0]["id"] == meta["message_id"]


async def test_a_provider_failure_ends_with_the_documented_error_event(api: Api, premium: None) -> None:
    api.app.state.ai = BrokenAI(["Half an answer"])
    headers = await signed_in(api)

    events = assert_documented_stream(await coach_chat(api.client, headers, message=QUESTION), "error")
    stored = await messages_of(api, headers, events[0][1]["conversation_id"])

    assert events[-1][1] == {"code": "unavailable"}
    assert (stored[0]["kind"], stored[0]["content"]) == ("error", "Half an answer")


async def test_the_same_key_replays_the_same_stream_without_a_second_answer(api: Api, premium: None) -> None:
    headers = await signed_in(api)

    first = sse_events((await coach_chat(api.client, headers, key="k", message=QUESTION)).text)
    again = sse_events((await coach_chat(api.client, headers, key="k", message=QUESTION)).text)
    stored = await messages_of(api, headers, first[0][1]["conversation_id"])

    assert again[0] == first[0]
    assert again[-1] == first[-1]
    assert "".join(d["text"] for n, d in again if n == "delta") == "".join(
        d["text"] for n, d in first if n == "delta"
    )
    assert len(stored) == 2


# --- prompt_id (coach.json `prompts`) ---


def test_api_md_lists_the_coach_json_prompts() -> None:
    assert documented_prompt_ids("whose label has no") == prompt_ids(SEED_COACH, placeholder=False)
    assert documented_prompt_ids("contextual") == prompt_ids(SEED_COACH, placeholder=True)
    # A Hindi caller's prompt_id is looked up in the Hindi overlay (`Accept-Language`).
    assert prompt_ids(SEED_COACH_HI, placeholder=False) == prompt_ids(SEED_COACH, placeholder=False)


@pytest.mark.parametrize("prompt", SEED_COACH["prompts"], ids=[p["id"] for p in SEED_COACH["prompts"]])
async def test_each_coach_json_prompt_id_is_accepted_or_refused_as_documented(
    api: Api, premium: None, prompt: dict[str, Any]
) -> None:
    headers = await signed_in(api)

    response = await coach_chat(api.client, headers, prompt_id=prompt["id"])

    if "{" in prompt["label"]:  # the phone fills these in and sends them as `message`
        error = assert_error(response, 422, "validation_failed")
        assert error["fields"] == {"prompt_id": {"key": "errors.field_invalid", "params": {}}}
        return
    conversation_id = assert_documented_stream(response, "done")[0][1]["conversation_id"]
    asked = (await messages_of(api, headers, conversation_id))[-1]
    assert (asked["prompt_id"], asked["content"]) == (prompt["id"], prompt["label"])


def test_every_phone_suggestion_chip_is_a_prompt_id_the_server_takes() -> None:
    """The phone's chips are coach.json prompts with `spec_example` (coach_engine.dart `chips`)."""
    chips = {prompt["id"] for prompt in PHONE_COACH["prompts"] if prompt.get("spec_example")}

    assert chips
    assert chips <= prompt_ids(SEED_COACH, placeholder=False)


# --- error bodies (API.md §2, §13) ---


async def test_signed_out_gets_401(api: Api) -> None:
    response = await coach_chat(api.client, {}, message=QUESTION)

    assert_error(response, 401, "unauthenticated")


async def test_a_free_person_gets_403_premium_required(api: Api) -> None:
    response = await coach_chat(api.client, await signed_in(api), message=QUESTION)

    assert_error(response, 403, "premium_required")


async def test_a_switched_off_coach_gets_503_coach_disabled(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.COACH_ENABLED, False)

    assert_error(await coach_chat(api.client, headers, message=QUESTION), 503, "coach_disabled")


async def test_a_spent_budget_gets_503_coach_quota_reached(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    await coach_chat(api.client, headers, key="first", message=QUESTION)
    async with api.db() as session:
        await session.execute(text("UPDATE coach_spend_monthly SET cost_inr = :budget"), BUDGET)
        await session.commit()

    response = await coach_chat(api.client, headers, key="second", message=QUESTION)

    assert_error(response, 503, "coach_quota_reached")


async def test_the_daily_cap_gets_429_with_its_params_and_retry_after(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.COACH, COACH_DEFAULTS | {"daily_messages": 1})
    await coach_chat(api.client, headers, key="first", message=QUESTION)

    response = await coach_chat(api.client, headers, key="second", message=QUESTION)

    error = assert_error(response, 429, "coach_daily_limit")
    assert set(error["params"]) == {"daily_limit", "retry_after_s"}
    assert error["params"]["daily_limit"] == 1
    assert response.headers["Retry-After"] == str(error["params"]["retry_after_s"])


@pytest.mark.parametrize(
    ("body", "path"),
    [
        ({"message": QUESTION, "prompt_id": "beginner_chest"}, "body"),
        ({}, "body"),
        ({"prompt_id": "not_a_prompt"}, "prompt_id"),
    ],
    ids=["both", "neither", "unknown prompt"],
)
async def test_a_bad_chat_body_gets_422_with_a_field_path(
    api: Api, premium: None, body: dict[str, Any], path: str
) -> None:
    response = await coach_chat(api.client, await signed_in(api), **body)

    error = assert_error(response, 422, "validation_failed")
    assert error["fields"][path]["key"] == "errors.field_invalid"


async def test_another_persons_conversation_gets_404_and_its_delete_204(api: Api, premium: None) -> None:
    owner = await signed_in(api)
    other = await signed_in(api, "ravi@example.com")
    first = sse_events((await coach_chat(api.client, owner, message=QUESTION)).text)
    conversation_id = first[0][1]["conversation_id"]

    follow_up = await coach_chat(api.client, other, conversation_id=conversation_id, message=QUESTION)
    read = await api.client.get(f"{CONVERSATIONS}/{conversation_id}/messages", headers=other)
    delete = await api.client.delete(f"{CONVERSATIONS}/{conversation_id}", headers=other)

    assert_error(follow_up, 404, "not_found")
    assert_error(read, 404, "not_found")
    assert delete.status_code == 204
    assert len(await messages_of(api, owner, conversation_id)) == 2


async def test_deleting_a_conversation_twice_gives_204_both_times(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    first = sse_events((await coach_chat(api.client, headers, message=QUESTION)).text)
    path = f"{CONVERSATIONS}/{first[0][1]['conversation_id']}"

    statuses = [(await api.client.delete(path, headers=headers)).status_code for _ in range(2)]

    assert statuses == [204, 204]


async def test_the_same_key_with_another_body_gets_422_idempotency_key_reused(
    api: Api, premium: None
) -> None:
    headers = await signed_in(api)
    await coach_chat(api.client, headers, key="k", message=QUESTION)

    response = await coach_chat(api.client, headers, key="k", message="Something else")

    assert_error(response, 422, "idempotency_key_reused")


async def test_usage_has_the_documented_fields(api: Api, premium: None) -> None:
    response = await api.client.get("/api/v1/ai-coach/usage", headers=await signed_in(api))

    assert response.json() == {"today_messages": 0, "daily_limit": COACH_DEFAULTS["daily_messages"]}


# --- OpenAPI against API.md §13 (routes and objects: test_docs_drift.py) ---


def test_openapi_says_what_api_md_says_about_the_chat(openapi: dict[str, Any]) -> None:
    chat = openapi["paths"]["/api/v1/ai-coach/chat"]["post"]
    headers = {p["name"]: p["required"] for p in chat["parameters"] if p["in"] == "header"}

    assert "text/event-stream" in chat["responses"]["200"]["content"]
    assert headers["Idempotency-Key"] is True  # API.md §13: IK (required)


def test_openapi_pages_the_lists_and_deletes_with_204(openapi: dict[str, Any]) -> None:
    paths = openapi["paths"]
    for path in (CONVERSATIONS, f"{CONVERSATIONS}/{{id}}/messages"):
        query = {p["name"] for p in paths[path]["get"]["parameters"] if p["in"] == "query"}
        assert {"limit", "cursor"} <= query, path

    assert "204" in paths[f"{CONVERSATIONS}/{{id}}"]["delete"]["responses"]


# --- the phone's coach today (owner: flutter-engineer unless named) ---


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: the phone has no coach client: coach_controller.dart:79 answers every question from the "
    "local CoachEngine; nothing calls POST /v1/ai-coach/chat, reads its event stream, or sends an "
    "Idempotency-Key and Accept-Language (flutter-engineer)",
)
def test_the_phone_calls_the_coach_api() -> None:
    sources = "".join(file.read_text() for file in (PHONE / "lib").rglob("*.dart"))

    assert "/v1/ai-coach/chat" in sources


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: CoachAnswerKind (coach_engine.dart:15) has no `model`, and the answer card labels every "
    "non-fixed answer 'Sample answer' (coach_answer_card.dart:67, isSample at coach_engine.dart:63); a real "
    "model answer must not carry that label (flutter-engineer)",
)
def test_the_phone_knows_every_answer_kind_the_server_sends() -> None:
    names = re.search(r"enum CoachAnswerKind \{([^}]*)\}", PHONE_ENGINE)
    assert names
    phone_kinds = {re.sub(r"([A-Z])", r"_\1", name.strip()).lower() for name in names.group(1).split(",")}

    assert {"model", "red_flag", "safety"} <= phone_kinds


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: the coach text box (coach_view.dart:195 FzTextField, fields.dart:40) has no maxLength, so "
    "the phone can send over 1000 characters and get 422 (API.md §13 message 1-1000). Cap it, then "
    "delete this test (flutter-engineer)",
)
def test_the_phone_caps_the_question_at_1000_characters() -> None:
    view = (PHONE / "lib/app/modules/coach/views/coach_view.dart").read_text()

    assert "maxLength" in view


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: the phone's locales (assets/locales/en_US.json, generated 2026-12-10) have no "
    "`states_errors_*` keys: copy_states.json `errors` (fitzone-design) was added after the last "
    "tool/sync_data.dart run, so a coach refusal can only show the generic 'went wrong on our side' error. "
    "Re-sync, regenerate the locales and map each code (flutter-engineer)",
)
@pytest.mark.parametrize(
    "code", ["coach_daily_limit", "coach_disabled", "coach_quota_reached", "premium_required"]
)
def test_the_phone_has_copy_for_each_coach_refusal(code: str) -> None:
    assert f"states_errors_{code}" in PHONE_LOCALE
