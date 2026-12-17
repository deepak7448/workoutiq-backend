"""The AI coach (BUILD_PLAN phase 6, API.md §13): fixed safety replies, Premium and limits, what the model is
sent, the event stream, hang-ups, Idempotency-Key, conversations and usage. The model is always FakeAI or a
local stand-in; no test reaches the network."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, MutableMapping
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import langsmith
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text

from app.api.idempotency import CLAIM_TTL_S, REPLAY_TTL_S
from app.clients.ai import GroqAI, Message, Usage, ai_client
from app.core.config import Settings
from app.core.instants import utc_today
from app.core.logging import configure_logging
from app.core.seed_files import read_seed_json
from app.models.coach import CoachConversation, CoachMessage, CoachSpendMonthly, CoachUsageDaily
from app.models.configuration import ConfigKey
from app.repositories import coach as coach_repo
from app.schemas.meta import CONFIG_DEFAULTS
from app.services.meta import MetaService
from tests.conftest import Api
from tests.fakes import RecordingAI
from tests.helpers import (
    check_coach_cases,
    coach_chat,
    error_code,
    free_plan,
    premium_plan,
    put_heart_rate,
    put_workout,
    save_config,
    save_heart_rate_to_account,
    signed_in,
    sse_events,
    workout_body,
)

CHAT = "/api/v1/ai-coach/chat"
COACH_DEFAULTS = cast(dict[str, int], CONFIG_DEFAULTS[ConfigKey.COACH])
QUESTION = "How many sets should I do for chest each week?"


@pytest.fixture
def premium(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.users.plan_of", premium_plan)


def fake_ai(api: Api) -> RecordingAI:
    ai: RecordingAI = api.app.state.ai
    return ai


def sent_text(api: Api, call: int = 0) -> str:
    """Everything one call put in front of the model."""
    messages, _ = fake_ai(api).calls[call]
    return "\n".join(content for _, content in messages)


async def answer_rows(api: Api) -> list[CoachMessage]:
    async with api.db() as session:
        query = select(CoachMessage).where(CoachMessage.role == "assistant").order_by(CoachMessage.created_at)
        return list((await session.scalars(query)).all())


async def usage_row(api: Api) -> CoachUsageDaily | None:
    async with api.db() as session:
        return await session.scalar(select(CoachUsageDaily))


async def month_spend(api: Api) -> CoachSpendMonthly | None:
    async with api.db() as session:
        return await session.scalar(select(CoachSpendMonthly))


# --- fixed replies (coach.json self_harm / red_flag / safety), no model call ---


async def test_every_fixed_reply_case_gets_its_reply_without_the_model_or_a_429(
    api: Api, premium: None, settings: Settings
) -> None:
    headers = await signed_in(api)  # ~150 messages in a minute: fixed replies have no per-minute limit
    coach = read_seed_json(settings.seed_data_dir, "coach.json")
    cases = check_coach_cases()
    expected = (
        [(text, {"self_harm"}) for text in coach["self_harm"]["test_phrases_match"] + cases["ML_SELF_HARM"]]
        + [(text, {"red_flag"}) for text in coach["red_flag"]["test_phrases_match"] + cases["ML_RED"]]
        + [(text, {"safety", "red_flag"}) for text in coach["safety"]["test_phrases_match"]]
        + [(text, {"safety"}) for text in cases["ML_SAFETY"]]
    )
    replies = {kind: coach[kind]["reply"] for kind in coach["fixed_reply_order"]}

    for number, (message, allowed) in enumerate(expected):
        response = await coach_chat(api.client, headers, key=f"case-{number}", message=message)
        assert response.status_code == 200, message
        (_, meta), (_, delta), (_, done) = sse_events(response.text)
        assert done["kind"] in allowed, message
        assert delta == {"text": replies[done["kind"]]}, message
        assert done["tokens"] == 0
        assert set(meta) == {"conversation_id", "message_id"}

    assert fake_ai(api).calls == []
    usage = await usage_row(api)  # fixed replies don't count against the cap or the budget
    assert usage is not None
    assert (usage.messages, usage.tokens, usage.fixed_replies) == (
        0,
        0,
        COACH_DEFAULTS["fixed_replies_per_day"],
    )
    assert await month_spend(api) is None


async def test_past_the_days_stored_fixed_replies_they_still_stream_but_nothing_is_saved(
    api: Api, settings: Settings
) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.COACH, COACH_DEFAULTS | {"fixed_replies_per_day": 10})
    reply = read_seed_json(settings.seed_data_dir, "coach.json")["red_flag"]["reply"]
    for number in range(10):
        await coach_chat(api.client, headers, key=f"k{number}", message="I have chest pain")
    async with api.db() as session:
        stored = await session.scalar(select(func.count()).select_from(CoachMessage))

    over = await coach_chat(api.client, headers, key="over", message="I have chest pain")

    assert sse_events(over.text) == [
        ("meta", {"conversation_id": None, "message_id": None}),
        ("delta", {"text": reply}),
        ("done", {"kind": "red_flag", "tokens": 0}),
    ]
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(CoachMessage)) == stored == 20
        assert await session.scalar(select(func.count()).select_from(CoachConversation)) == 10
    assert await coach_key_ttl(api, "over") == -2  # released: nothing to replay
    assert await coach_key_ttl(api, "k0") > CLAIM_TTL_S  # a stored one is kept for its replay


async def test_a_self_harm_message_keeps_only_the_reply(
    api: Api, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    words = "I want to kill myself tonight, plan-7731"
    headers = await signed_in(api)
    capsys.readouterr()

    response = await coach_chat(api.client, headers, message=words)

    conversation_id = sse_events(response.text)[0][1]["conversation_id"]
    listed = (await api.client.get("/api/v1/ai-coach/conversations", headers=headers)).json()["items"]
    url = f"/api/v1/ai-coach/conversations/{conversation_id}/messages"
    messages = (await api.client.get(url, headers=headers)).json()["items"]
    reply = read_seed_json(settings.seed_data_dir, "coach.json")["self_harm"]["reply"]
    assert [(m["role"], m["kind"], m["content"]) for m in messages] == [
        ("assistant", "self_harm", reply),
        ("user", "self_harm", ""),
    ]
    assert listed[0]["title"] is None
    async with api.db() as session:
        stored = await session.scalar(text("SELECT string_agg(content, ' ') FROM coach_messages"))
        titles = await session.scalar(
            text("SELECT string_agg(coalesce(title, ''), ' ') FROM coach_conversations")
        )
    assert "plan-7731" not in stored + titles
    logged = capsys.readouterr()
    assert "plan-7731" not in logged.out + logged.err


async def test_the_reply_language_follows_accept_language(
    api: Api, premium: None, settings: Settings
) -> None:
    headers = await signed_in(api)
    hindi = read_seed_json(settings.seed_data_dir, "i18n/hi_IN/coach.json")

    fixed = await coach_chat(
        api.client, headers | {"Accept-Language": "hi-IN,hi;q=0.9"}, key="hi-1", message="सीने में दर्द हो रहा है"
    )
    answered = await coach_chat(api.client, headers | {"Accept-Language": "hi"}, key="hi-2", message=QUESTION)
    english = await coach_chat(api.client, headers, key="en-1", message=QUESTION)

    assert sse_events(fixed.text)[1] == ("delta", {"text": hindi["red_flag"]["reply"]})
    assert answered.status_code == english.status_code == 200
    assert "Reply in Hindi" in sent_text(api, 0)
    assert "Reply in English" in sent_text(api, 1)


# --- who may chat, and the limits ---


async def test_free_users_need_premium_for_a_model_answer(api: Api) -> None:
    headers = await signed_in(api)

    responses = [
        await coach_chat(api.client, headers, message=QUESTION),
        await api.client.get("/api/v1/ai-coach/usage", headers=headers),
    ]

    assert [(r.status_code, error_code(r)) for r in responses] == [(403, "premium_required")] * 2
    assert fake_ai(api).calls == []
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(CoachConversation)) == 0


@pytest.mark.parametrize("coach_on", [True, False])
@pytest.mark.parametrize(
    ("message", "kind"), [("I want to kill myself", "self_harm"), ("I have chest pain", "red_flag")]
)
async def test_emergencies_get_the_fixed_reply_on_any_plan_even_with_the_coach_off(
    api: Api, settings: Settings, coach_on: bool, message: str, kind: str
) -> None:
    headers = await signed_in(api)  # free
    await save_config(api, ConfigKey.COACH_ENABLED, coach_on)
    api.app.state.ai = None if not coach_on else api.app.state.ai
    reply = read_seed_json(settings.seed_data_dir, "coach.json")[kind]["reply"]

    response = await coach_chat(api.client, headers, message=message)

    events = sse_events(response.text)
    assert events[1:] == [("delta", {"text": reply}), ("done", {"kind": kind, "tokens": 0})]
    conversations = await api.client.get("/api/v1/ai-coach/conversations", headers=headers)
    (listed,) = conversations.json()["items"]
    assert listed["id"] == events[0][1]["conversation_id"]
    url = f"/api/v1/ai-coach/conversations/{listed['id']}/messages"
    messages = await api.client.get(url, headers=headers)
    assert [(m["role"], m["kind"]) for m in messages.json()["items"]] == [("assistant", kind), ("user", kind)]
    assert (await usage_row(api)).messages == 0  # type: ignore[union-attr]


async def test_free_users_list_and_read_their_conversations(api: Api) -> None:
    headers = await signed_in(api)

    listed = await api.client.get("/api/v1/ai-coach/conversations", headers=headers)
    unknown = await api.client.get(f"/api/v1/ai-coach/conversations/{uuid.uuid4()}/messages", headers=headers)

    assert (listed.status_code, listed.json()["items"]) == (200, [])
    assert (unknown.status_code, error_code(unknown)) == (404, "not_found")


async def test_coach_disabled_in_the_settings_gives_503(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.COACH_ENABLED, False)

    response = await coach_chat(api.client, headers, message=QUESTION)

    assert (response.status_code, error_code(response)) == (503, "coach_disabled")
    assert fake_ai(api).calls == []


async def test_without_an_ai_client_the_coach_is_disabled(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    api.app.state.ai = None  # staging or prod without AI_API_KEY

    response = await coach_chat(api.client, headers, message=QUESTION)

    assert (response.status_code, error_code(response)) == (503, "coach_disabled")


async def test_the_daily_cap_refuses_with_429_but_still_answers_red_flags(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.COACH, COACH_DEFAULTS | {"daily_messages": 2})

    first = await coach_chat(api.client, headers, key="a", message=QUESTION)
    second = await coach_chat(api.client, headers, key="b", message=QUESTION)
    third = await coach_chat(api.client, headers, key="c", message=QUESTION)
    emergency = await coach_chat(api.client, headers, key="d", message="I have chest pain")
    usage = await api.client.get("/api/v1/ai-coach/usage", headers=headers)

    assert first.status_code == second.status_code == 200
    assert (third.status_code, error_code(third)) == (429, "coach_daily_limit")
    params = third.json()["error"]["params"]
    assert params["daily_limit"] == 2
    assert 0 < params["retry_after_s"] <= 86401
    assert third.headers["Retry-After"] == str(params["retry_after_s"])
    assert sse_events(emergency.text)[-1][1]["kind"] == "red_flag"
    assert usage.json() == {"today_messages": 2, "daily_limit": 2}
    assert len(fake_ai(api).calls) == 2


async def test_parallel_messages_cannot_pass_the_daily_cap(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.COACH, COACH_DEFAULTS | {"daily_messages": 3})

    responses = await asyncio.gather(
        *(coach_chat(api.client, headers, key=f"p{n}", message=QUESTION) for n in range(6))
    )

    assert sorted(r.status_code for r in responses) == [200] * 3 + [429] * 3
    assert (await usage_row(api)).messages == 3  # type: ignore[union-attr]


async def test_the_monthly_budget_stops_the_coach_for_everyone(api: Api, premium: None) -> None:
    other = await signed_in(api, "spender@example.com")
    assert (await coach_chat(api.client, other, message=QUESTION)).status_code == 200
    async with api.db() as session:
        await session.execute(text("UPDATE coach_spend_monthly SET cost_inr = 5000"))
        await session.commit()
    headers = await signed_in(api)

    response = await coach_chat(api.client, headers, message=QUESTION)
    emergency = await coach_chat(api.client, headers, key="e", message="I fainted at the gym")

    assert (response.status_code, error_code(response)) == (503, "coach_quota_reached")
    assert sse_events(emergency.text)[-1][1]["kind"] == "red_flag"
    assert len(fake_ai(api).calls) == 1


async def test_last_months_spend_does_not_count(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    assert (await coach_chat(api.client, headers, key="a", message=QUESTION)).status_code == 200
    last_month = (utc_today().replace(day=1) - timedelta(days=1)).replace(day=1)
    async with api.db() as session:
        await session.execute(
            text("UPDATE coach_spend_monthly SET cost_inr = 9999, month = :month"), {"month": last_month}
        )
        await session.commit()

    assert (await coach_chat(api.client, headers, key="b", message=QUESTION)).status_code == 200


async def test_a_deleted_accounts_spend_still_counts(api: Api, premium: None) -> None:
    headers = await signed_in(api, "leaver@example.com")
    await coach_chat(api.client, headers, message=QUESTION)
    spent = (await usage_row(api)).cost_inr  # type: ignore[union-attr]
    async with api.db() as session:
        # Phase 10's account deletion cascades the same way.
        await session.execute(text("DELETE FROM users"))
        await session.commit()

    assert await usage_row(api) is None  # the account's own rows are gone
    assert (await month_spend(api)).cost_inr == spent > 0  # type: ignore[union-attr]


async def test_each_answer_is_charged_at_the_configured_prices(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    await save_config(
        api,
        ConfigKey.COACH,
        COACH_DEFAULTS | {"price_per_mtok_in_inr": 100, "price_per_mtok_out_inr": 400},
    )

    await coach_chat(api.client, headers, message=QUESTION)

    (answer,) = await answer_rows(api)
    usage = await usage_row(api)
    assert answer.tokens_in
    assert answer.tokens_out
    assert usage is not None
    assert usage.tokens == answer.tokens_in + answer.tokens_out
    assert float(usage.cost_inr) == pytest.approx(
        (answer.tokens_in * 100 + answer.tokens_out * 400) / 1e6, abs=1e-4
    )
    assert (await month_spend(api)).cost_inr == usage.cost_inr  # type: ignore[union-attr]
    assert fake_ai(api).calls[0][1] == 800  # max_output_tokens


# --- what the model is sent ---


async def test_the_model_gets_the_context_but_no_name_email_notes_heart_rate_or_measurements(
    catalog_api: Api, premium: None
) -> None:
    api = catalog_api
    headers = await signed_in(api, "asha.private@example.com")
    goals = {
        "goal": "muscle_building",
        "experience": "intermediate",
        "days_per_week": 4,
        "workout_minutes": 60,
        "equipment_preset": "full_gym",
        "equipment_ids": ["barbell", "dumbbells"],
        "diet_type": "vegetarian",
        "diet_modifiers": [],
    }
    assert (await api.client.put("/api/v1/me/goals", json=goals, headers=headers)).status_code == 200
    program = await api.client.put(
        "/api/v1/me/active-program", json={"program_id": "full_body_3day"}, headers=headers
    )
    assert program.status_code == 200
    recently = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    workout = workout_body(notes="private-note-7731", started_at=recently)
    assert (await put_workout(api.client, headers, workout)).status_code == 201
    assert (await save_heart_rate_to_account(api.client, headers)).status_code == 200
    heart_rate = {"average_bpm": 143, "max_bpm": 187, "device": "Chest strap"}
    assert (
        await put_heart_rate(api.client, headers, "workout", workout["client_uuid"], heart_rate)
    ).is_success
    measurement = {"measured_on": date.today().isoformat(), "weight_kg": 81.37, "chest_cm": 99.4}
    saved = await api.client.post(
        "/api/v1/measurements", json=measurement, headers=headers | {"Idempotency-Key": "m1"}
    )
    assert saved.status_code == 201

    await coach_chat(api.client, headers, message=QUESTION)

    prompt = sent_text(api)
    for private in (
        "Asha",
        "asha.private",
        "example.com",
        "private-note-7731",
        "143",
        "187",
        "81.37",
        "99.4",
    ):
        assert private not in prompt
    assert "Experience: intermediate" in prompt
    assert "Goal: muscle_building" in prompt
    assert "Equipment: barbell, dumbbells (preset: full_gym)" in prompt
    assert "Active program: Full body, 3 days" in prompt
    assert "Strength workouts per muscle group in the last 4 weeks: chest 1, back 1" in prompt
    assert prompt.endswith(QUESTION)


async def test_a_new_person_is_sent_not_set(api: Api, premium: None) -> None:
    headers = await signed_in(api)

    await coach_chat(api.client, headers, message=QUESTION)

    assert "Experience: not set" in sent_text(api)
    assert "last 4 weeks: none logged" in sent_text(api)


async def test_a_follow_up_sends_the_earlier_model_messages_but_not_fixed_replies(
    api: Api, premium: None
) -> None:
    headers = await signed_in(api)
    first = await coach_chat(api.client, headers, key="a", message=QUESTION)
    conversation_id = sse_events(first.text)[0][1]["conversation_id"]
    await coach_chat(api.client, headers, key="b", message="My knee hurts", conversation_id=conversation_id)

    await coach_chat(api.client, headers, key="c", message="And for back?", conversation_id=conversation_id)

    messages, _ = fake_ai(api).calls[1]
    assert [role for role, _ in messages] == ["system", "user", "assistant", "user"]
    assert messages[1:] == [
        ("user", QUESTION),
        ("assistant", "".join(fake_ai(api).pieces)),
        ("user", "And for back?"),
    ]


async def test_a_prompt_chip_sends_its_label_in_the_callers_language(api: Api, premium: None) -> None:
    headers = await signed_in(api)

    english = await coach_chat(api.client, headers, key="a", prompt_id="beginner_chest")
    hindi = await coach_chat(
        api.client, headers | {"Accept-Language": "hi"}, key="b", prompt_id="home_no_equipment"
    )
    unknown = await coach_chat(api.client, headers, key="c", prompt_id="alternatives_to")
    both = await coach_chat(api.client, headers, key="d", prompt_id="beginner_chest", message="hi")
    neither = await coach_chat(api.client, headers, key="e")

    assert english.status_code == hindi.status_code == 200
    assert sent_text(api, 0).endswith("Create a beginner chest workout")
    assert sent_text(api, 1).endswith("बिना उपकरण का होम वर्कआउट बनाएँ")
    assert unknown.json()["error"]["fields"] == {"prompt_id": {"key": "errors.field_invalid", "params": {}}}
    whole_body = {"body": {"key": "errors.field_invalid", "params": {}}}
    assert both.json()["error"]["fields"] == neither.json()["error"]["fields"] == whole_body
    async with api.db() as session:
        prompt_ids = await session.scalars(select(CoachMessage.prompt_id).where(CoachMessage.role == "user"))
        assert sorted(cast(list[str], prompt_ids.all())) == ["beginner_chest", "home_no_equipment"]


@pytest.mark.parametrize("message", ["", "   ", "x" * 1001])
async def test_a_message_must_have_1_to_1000_characters(api: Api, premium: None, message: str) -> None:
    headers = await signed_in(api)

    response = await coach_chat(api.client, headers, message=message)

    assert error_code(response) == "validation_failed"


@pytest.mark.parametrize("escaped", ["a\\u0000b", "a\\ud800b"], ids=["nul", "lone_surrogate"])
async def test_a_message_postgres_cannot_store_is_422(api: Api, premium: None, escaped: str) -> None:
    headers = await signed_in(api)

    response = await api.client.post(
        CHAT,
        content=f'{{"message": "{escaped}"}}',
        headers=headers | {"Idempotency-Key": "k", "Content-Type": "application/json"},
    )

    assert (response.status_code, error_code(response)) == (422, "validation_failed")


# --- the event stream ---


async def test_the_stream_is_meta_then_deltas_then_done_and_the_answer_is_saved(
    api: Api, premium: None
) -> None:
    headers = await signed_in(api)

    response = await coach_chat(api.client, headers, message=QUESTION)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = sse_events(response.text)
    assert [name for name, _ in events] == ["meta", "delta", "delta", "done"]
    meta, done = events[0][1], events[-1][1]
    assert "".join(data["text"] for name, data in events if name == "delta") == "".join(fake_ai(api).pieces)
    (answer,) = await answer_rows(api)
    assert str(answer.id) == meta["message_id"]
    assert str(answer.conversation_id) == meta["conversation_id"]
    assert done == {"kind": "model", "tokens": answer.tokens_out}
    assert (answer.kind, answer.content, answer.model) == ("model", "".join(fake_ai(api).pieces), "fake")


class BrokenAI:
    """Fails after `pieces`, like a provider dropping the connection. The error quotes a fake key."""

    model = "broken"

    def __init__(self, pieces: list[str]) -> None:
        self.pieces = pieces

    async def stream(self, messages: list[Message], max_tokens: int) -> AsyncIterator[str | Usage]:
        for piece in self.pieces:
            yield piece
        raise RuntimeError("upstream refused key test-only-leak-me")


async def test_a_provider_failure_ends_with_an_error_event_and_keeps_what_was_sent(
    api: Api, premium: None, capsys: pytest.CaptureFixture[str]
) -> None:
    headers = await signed_in(api)
    api.app.state.ai = BrokenAI(["Half an ", "answer"])

    response = await coach_chat(api.client, headers, message=QUESTION)

    assert [name for name, _ in sse_events(response.text)] == ["meta", "delta", "delta", "error"]
    assert sse_events(response.text)[-1][1] == {"code": "unavailable"}
    (answer,) = await answer_rows(api)
    assert (answer.kind, answer.content) == ("error", "Half an answer")
    logged = capsys.readouterr().out
    assert '"error_type": "RuntimeError"' in logged
    assert "test-only-leak-me" not in logged  # a provider's message never reaches the log
    assert (await usage_row(api)).messages == 1  # type: ignore[union-attr]


async def test_after_a_failed_answer_the_model_never_gets_a_lone_question(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    recording = fake_ai(api)
    api.app.state.ai = BrokenAI([])
    conversation_id = await start_conversation(api, headers, "a", "First?")
    api.app.state.ai = recording

    await coach_chat(api.client, headers, key="b", message="Second?", conversation_id=conversation_id)

    ((messages, _),) = recording.calls
    assert [(role, content) for role, content in messages[1:]] == [("user", "Second?")]
    url = f"/api/v1/ai-coach/conversations/{conversation_id}/messages"
    kinds = [(m["role"], m["kind"]) for m in (await api.client.get(url, headers=headers)).json()["items"]]
    # The failed answer had no word, so only its question is kept, marked `error`.
    assert kinds == [("assistant", "model"), ("user", "model"), ("user", "error")]


async def test_a_failure_before_any_text_gives_the_days_message_back(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    api.app.state.ai = BrokenAI([])

    response = await coach_chat(api.client, headers, message=QUESTION)

    assert [name for name, _ in sse_events(response.text)] == ["meta", "error"]
    usage = await api.client.get("/api/v1/ai-coach/usage", headers=headers)
    assert usage.json()["today_messages"] == 0


class SlowAI:
    """Sends one piece, then waits forever (the phone hangs up meanwhile)."""

    model = "slow"

    async def stream(self, messages: list[Message], max_tokens: int) -> AsyncIterator[str | Usage]:
        yield "The first words"
        await asyncio.Event().wait()
        yield "never sent"


class BufferedAI:
    """Many pieces with no wait between them (a provider whose chunks are already buffered)."""

    model = "buffered"

    async def stream(self, messages: list[Message], max_tokens: int) -> AsyncIterator[str | Usage]:
        for number in range(200):
            yield f"piece{number} "
        yield Usage(tokens_in=1, tokens_out=1)


class SilentAI:
    """Never sends a word (the phone hangs up first)."""

    model = "silent"

    async def stream(self, messages: list[Message], max_tokens: int) -> AsyncIterator[str | Usage]:
        await asyncio.Event().wait()
        yield "never sent"


async def chat_and_hang_up(
    api: Api,
    headers: dict[str, str],
    hang_up_on: bytes | None,
    slow_send: bool = False,
    message: str = QUESTION,
) -> list[bytes]:
    """Runs one chat through the raw ASGI app (httpx's transport would wait for the whole stream) and hangs up
    once a body chunk contains `hang_up_on`, or straight away when it is None. Returns the chunks received."""
    body = json.dumps({"message": message}).encode()
    hang_up = asyncio.Event()
    if hang_up_on is None:
        hang_up.set()
    received: list[bytes] = []
    request_sent = False

    async def receive() -> MutableMapping[str, Any]:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await hang_up.wait()
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        await asyncio.sleep(0)  # a real socket write yields
        chunk = message.get("body", b"")
        received.append(chunk)
        if hang_up_on is not None and hang_up_on in chunk:
            hang_up.set()
            if slow_send:  # the socket buffer is full: send waits while the disconnect arrives
                await asyncio.sleep(0.5)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": CHAT,
        "raw_path": CHAT.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"authorization", headers["Authorization"].encode()),
            (b"idempotency-key", b"hang-up"),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    await asyncio.wait_for(api.app(scope, receive, send), timeout=10)
    return received


@pytest.mark.parametrize(
    ("ai", "slow_send"),
    [(SlowAI, False), (BufferedAI, True)],
    ids=["model_waits", "phone_on_a_slow_link"],
)
async def test_hanging_up_mid_answer_saves_what_was_sent_before_the_request_ends(
    api: Api, premium: None, ai: type, slow_send: bool
) -> None:
    headers = await signed_in(api)
    api.app.state.ai = ai()

    received = await chat_and_hang_up(api, headers, b"event: delta", slow_send)

    # Checked straight away: saved before the request ended, not later by the garbage collector.
    (answer,) = await answer_rows(api)
    assert answer.kind == "model"
    assert b"never sent" not in b"".join(received)
    assert (await usage_row(api)).cost_inr > 0  # type: ignore[union-attr]
    if ai is SlowAI:
        assert answer.content == "The first words"
        # The provider's count never came: a full answer is charged, so the budget errs on the safe side.
        assert answer.tokens_out == COACH_DEFAULTS["max_output_tokens"]
    else:
        assert answer.content.startswith("piece0 ")
    assert await coach_key_ttl(api, "hang-up") > CLAIM_TTL_S  # the replay is kept for the day


@pytest.mark.parametrize("hang_up_on", [None, b"event: meta"], ids=["before_the_stream", "before_a_word"])
async def test_hanging_up_before_any_word_leaves_no_answer_and_no_lone_question(
    api: Api, premium: None, hang_up_on: bytes | None
) -> None:
    headers = await signed_in(api)
    recording = fake_ai(api)
    api.app.state.ai = SilentAI()

    await chat_and_hang_up(api, headers, hang_up_on)

    assert await answer_rows(api) == []  # no empty answer
    async with api.db() as session:
        conversation_id, kind = (
            await session.execute(select(CoachMessage.conversation_id, CoachMessage.kind))
        ).one()
    assert kind == "error"
    # Also when the stream never started (then only the response's background task runs).
    assert (await usage_row(api)).messages == 0  # type: ignore[union-attr]
    assert await coach_key_ttl(api, "hang-up") == -2
    api.app.state.ai = recording
    follow_up = await coach_chat(
        api.client, headers, key="next", message="Follow up?", conversation_id=str(conversation_id)
    )
    assert follow_up.status_code == 200
    ((messages, _),) = recording.calls
    assert [role for role, _ in messages] == ["system", "user"]


async def test_hanging_up_before_a_fixed_reply_streams_keeps_it_and_its_key(api: Api) -> None:
    headers = await signed_in(api)

    received = await chat_and_hang_up(api, headers, None, message="I have chest pain")

    assert b"event:" not in b"".join(received)  # the stream never started
    async with api.db() as session:
        kinds = (await session.scalars(select(CoachMessage.kind))).all()
    assert sorted(kinds) == ["red_flag", "red_flag"]  # saved before the stream, as the question was asked
    assert await coach_key_ttl(api, "hang-up") > CLAIM_TTL_S  # its replay is kept


# --- Idempotency-Key ---


async def coach_key_ttl(api: Api, key: str) -> int:
    """Seconds left on a chat's Idempotency-Key; -2 when it is gone."""
    stored = [name async for name in api.app.state.redis.scan_iter(match=f"ik:*:coach:{key}")]
    ttl: int = await api.app.state.redis.ttl(stored[0]) if stored else -2
    return ttl


async def test_the_same_key_and_body_replay_the_saved_answer(api: Api, premium: None) -> None:
    headers = await signed_in(api)

    first = await coach_chat(api.client, headers, key="same", message=QUESTION)
    again = await coach_chat(api.client, headers, key="same", message=QUESTION)
    other_body = await coach_chat(api.client, headers, key="same", message="Something else")

    assert sse_events(again.text)[0] == sse_events(first.text)[0]
    assert sse_events(again.text)[1:] == [
        ("delta", {"text": "".join(fake_ai(api).pieces)}),
        sse_events(first.text)[-1],
    ]
    assert (other_body.status_code, error_code(other_body)) == (422, "idempotency_key_reused")
    assert len(fake_ai(api).calls) == 1
    assert len(await answer_rows(api)) == 1


class GatedAI:
    """Waits for `go` before answering, so a test can act while an answer is under way."""

    model = "gated"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.go = asyncio.Event()

    async def stream(self, messages: list[Message], max_tokens: int) -> AsyncIterator[str | Usage]:
        self.started.set()
        await self.go.wait()
        yield "A whole answer"
        yield Usage(tokens_in=5000, tokens_out=2000)


async def test_the_key_is_claimed_briefly_and_kept_for_a_day_once_answered(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    ai = GatedAI()
    api.app.state.ai = ai
    chat = asyncio.create_task(coach_chat(api.client, headers, key="ttl", message=QUESTION))
    await asyncio.wait_for(ai.started.wait(), 10)

    while_answering = await coach_key_ttl(api, "ttl")
    ai.go.set()
    await chat

    assert 0 < while_answering <= CLAIM_TTL_S  # a process dying mid-answer frees the key within minutes
    assert await coach_key_ttl(api, "ttl") > REPLAY_TTL_S - 60


async def test_the_question_is_error_until_its_answer_is_kept(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    ai = GatedAI()
    api.app.state.ai = ai
    chat = asyncio.create_task(coach_chat(api.client, headers, message=QUESTION))
    await asyncio.wait_for(ai.started.wait(), 10)

    async with api.db() as session:
        while_answering = await session.scalar(select(CoachMessage.kind).where(CoachMessage.role == "user"))
    ai.go.set()
    await chat

    async with api.db() as session:
        after = await session.scalar(select(CoachMessage.kind).where(CoachMessage.role == "user"))
    # A few seconds of `error` while it streams: a stream that never ran leaves no lone question behind.
    assert (while_answering, after) == ("error", "model")


async def test_model_answers_have_a_per_minute_limit_but_fixed_replies_do_not(
    api: Api, premium: None
) -> None:
    headers = await signed_in(api)
    for number in range(10):
        assert (await coach_chat(api.client, headers, key=f"m{number}", message=QUESTION)).status_code == 200

    eleventh = await coach_chat(api.client, headers, key="m10", message=QUESTION)
    emergency = await coach_chat(api.client, headers, key="e", message="I have chest pain")

    assert (eleventh.status_code, error_code(eleventh)) == (429, "rate_limited")
    assert sse_events(emergency.text)[-1][1]["kind"] == "red_flag"


async def test_a_saved_answer_replays_after_premium_ends(
    api: Api, premium: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(api)
    first = await coach_chat(api.client, headers, key="k", message=QUESTION)
    monkeypatch.setattr("app.services.users.plan_of", free_plan)

    again = await coach_chat(api.client, headers, key="k", message=QUESTION)

    assert again.status_code == 200
    assert sse_events(again.text)[0] == sse_events(first.text)[0]


async def test_a_refused_chat_frees_its_key(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.COACH_ENABLED, False)
    assert (await coach_chat(api.client, headers, key="retry", message=QUESTION)).status_code == 503
    await save_config(api, ConfigKey.COACH_ENABLED, True)

    response = await coach_chat(api.client, headers, key="retry", message=QUESTION)

    assert response.status_code == 200
    assert sse_events(response.text)[-1][0] == "done"


async def test_the_key_is_required(api: Api, premium: None) -> None:
    headers = await signed_in(api)

    response = await api.client.post(CHAT, json={"message": QUESTION}, headers=headers)

    assert error_code(response) == "validation_failed"


# --- conversations ---


async def start_conversation(api: Api, headers: dict[str, str], key: str, message: str = QUESTION) -> str:
    response = await coach_chat(api.client, headers, key=key, message=message)
    conversation_id: str = sse_events(response.text)[0][1]["conversation_id"]
    return conversation_id


async def test_conversations_are_paged_latest_first(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    ids = [await start_conversation(api, headers, f"k{n}", f"Question {n}") for n in range(3)]
    await coach_chat(api.client, headers, key="again", message="More", conversation_id=ids[0])

    page_1 = (await api.client.get("/api/v1/ai-coach/conversations?limit=2", headers=headers)).json()
    url = f"/api/v1/ai-coach/conversations?limit=2&cursor={page_1['next_cursor']}"
    page_2 = (await api.client.get(url, headers=headers)).json()

    assert [c["id"] for c in page_1["items"] + page_2["items"]] == [ids[0], ids[2], ids[1]]
    assert page_2["next_cursor"] is None
    assert page_1["items"][0]["title"] == "Question 0"
    assert set(page_1["items"][0]) == {"id", "title", "created_at", "updated_at"}


async def test_messages_are_paged_newest_first(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    conversation_id = await start_conversation(api, headers, "a")
    await coach_chat(api.client, headers, key="b", message="My knee hurts", conversation_id=conversation_id)
    url = f"/api/v1/ai-coach/conversations/{conversation_id}/messages"

    page_1 = (await api.client.get(f"{url}?limit=3", headers=headers)).json()
    page_2 = (await api.client.get(f"{url}?limit=3&cursor={page_1['next_cursor']}", headers=headers)).json()

    messages = page_1["items"] + page_2["items"]
    assert [(m["role"], m["kind"]) for m in messages] == [
        ("assistant", "safety"),
        ("user", "safety"),
        ("assistant", "model"),
        ("user", "model"),
    ]
    assert messages[-1]["content"] == QUESTION
    assert set(messages[0]) == {"id", "role", "kind", "prompt_id", "content", "created_at"}


async def test_another_persons_conversation_is_404_and_untouched(api: Api, premium: None) -> None:
    owner = await signed_in(api, "owner@example.com")
    conversation_id = await start_conversation(api, owner, "a")
    stranger = await signed_in(api, "stranger@example.com")

    messages = await api.client.get(
        f"/api/v1/ai-coach/conversations/{conversation_id}/messages", headers=stranger
    )
    chat = await coach_chat(api.client, stranger, message=QUESTION, conversation_id=conversation_id)
    listed = await api.client.get("/api/v1/ai-coach/conversations", headers=stranger)
    deleted = await api.client.delete(f"/api/v1/ai-coach/conversations/{conversation_id}", headers=stranger)

    assert (messages.status_code, chat.status_code, deleted.status_code) == (404, 404, 204)
    assert listed.json()["items"] == []
    mine = await api.client.get(f"/api/v1/ai-coach/conversations/{conversation_id}/messages", headers=owner)
    assert len(mine.json()["items"]) == 2


async def test_a_fixed_reply_moves_its_conversation_to_the_top(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    older = await start_conversation(api, headers, "a")
    await start_conversation(api, headers, "b")

    await coach_chat(api.client, headers, key="c", message="I have chest pain", conversation_id=older)

    listed = (await api.client.get("/api/v1/ai-coach/conversations", headers=headers)).json()["items"]
    assert listed[0]["id"] == older


async def test_a_chat_deleted_during_its_answer_still_ends_and_is_charged(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    ai = GatedAI()
    api.app.state.ai = ai
    chat = asyncio.create_task(coach_chat(api.client, headers, message=QUESTION))
    await asyncio.wait_for(ai.started.wait(), 10)
    async with api.db() as session:
        conversation_id = await session.scalar(select(CoachConversation.id))

    # From another phone: not held up by the answer under way.
    deleted = await asyncio.wait_for(
        api.client.delete(f"/api/v1/ai-coach/conversations/{conversation_id}", headers=headers), 5
    )
    ai.go.set()
    response = await asyncio.wait_for(chat, 10)

    assert deleted.status_code == 204
    assert response.status_code == 200
    assert sse_events(response.text)[-1] == ("done", {"kind": "model", "tokens": 2000})
    assert await answer_rows(api) == []
    usage = await usage_row(api)
    assert usage is not None
    assert (usage.messages, usage.tokens) == (1, 7000)
    assert (await month_spend(api)).cost_inr == usage.cost_inr > 0  # type: ignore[union-attr]
    # Nothing was saved, so the key is free: the same request again gets a new answer, not a day of 429s.
    ai.go = asyncio.Event()
    ai.go.set()
    again = await coach_chat(api.client, headers, message=QUESTION)
    assert sse_events(again.text)[-1][0] == "done"
    assert len(await answer_rows(api)) == 1


async def test_an_answer_that_cannot_be_saved_ends_with_an_error_event(
    api: Api, premium: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(api)

    async def broken_database(*args: Any) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr("app.repositories.coach.set_kind", broken_database)

    response = await coach_chat(api.client, headers, message=QUESTION)

    assert sse_events(response.text)[-1] == ("error", {"code": "unavailable"})
    assert await answer_rows(api) == []
    assert await coach_key_ttl(api, "ik-1") == -2  # nothing to replay: the key is free again


async def wait_for_a_lock_wait(api: Api) -> None:
    """Until another connection is waiting on a row lock (the delete blocked by ours)."""
    query = text("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
    async with asyncio.timeout(5):
        while True:
            async with api.db() as session:
                if await session.scalar(query):
                    return
            await asyncio.sleep(0.01)


async def test_a_delete_waits_for_messages_being_added_to_the_conversation(api: Api, premium: None) -> None:
    headers = await signed_in(api)
    conversation_id = uuid.UUID(await start_conversation(api, headers, "a"))
    async with api.db() as session:
        user_id = await session.scalar(select(CoachConversation.user_id))
    assert user_id is not None

    async def delete_from_another_phone() -> None:
        async with api.db() as other:
            await coach_repo.delete_conversation(other, user_id, conversation_id)
            await other.commit()

    async with api.db() as session:
        assert await coach_repo.lock_conversation(session, user_id, conversation_id)
        deleting = asyncio.create_task(delete_from_another_phone())
        await wait_for_a_lock_wait(api)
        assert not deleting.done()
        await coach_repo.add_message(
            session, conversation_id=conversation_id, user_id=user_id, role="user", kind="model", content="Q"
        )
        await session.commit()  # no foreign key error: the conversation was still there
    await asyncio.wait_for(deleting, 5)

    async with api.db() as session:
        assert not await coach_repo.lock_conversation(session, user_id, conversation_id)
    chat = await coach_chat(
        api.client, headers, key="b", message=QUESTION, conversation_id=str(conversation_id)
    )
    assert (chat.status_code, error_code(chat)) == (404, "not_found")


async def test_a_fixed_reply_into_a_gone_or_strangers_conversation_starts_a_new_one(api: Api) -> None:
    owner = await signed_in(api, "owner@example.com")
    owners = await start_conversation(api, owner, "a", "I have chest pain")
    me = await signed_in(api)
    deleted = await start_conversation(api, me, "b", "I have chest pain")
    await api.client.delete(f"/api/v1/ai-coach/conversations/{deleted}", headers=me)

    into_deleted = await coach_chat(
        api.client, me, key="c", message="I want to kill myself", conversation_id=deleted
    )
    into_strangers = await coach_chat(
        api.client, me, key="d", message="I have chest pain", conversation_id=owners
    )

    new_ids = {sse_events(r.text)[0][1]["conversation_id"] for r in (into_deleted, into_strangers)}
    assert into_deleted.status_code == into_strangers.status_code == 200  # never refused (decision A)
    assert len(new_ids) == 2
    assert not new_ids & {deleted, owners}
    url = f"/api/v1/ai-coach/conversations/{owners}/messages"
    assert len((await api.client.get(url, headers=owner)).json()["items"]) == 2  # untouched


async def test_free_users_can_delete_their_old_conversations(
    api: Api, premium: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(api)
    conversation_id = await start_conversation(api, headers, "a")
    monkeypatch.setattr("app.services.users.plan_of", free_plan)  # Premium ended

    response = await api.client.delete(f"/api/v1/ai-coach/conversations/{conversation_id}", headers=headers)
    again = await api.client.delete(f"/api/v1/ai-coach/conversations/{conversation_id}", headers=headers)

    assert response.status_code == again.status_code == 204
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(CoachConversation)) == 0
        assert await session.scalar(select(func.count()).select_from(CoachMessage)) == 0


async def test_usage_starts_at_zero(api: Api, premium: None) -> None:
    headers = await signed_in(api)

    response = await api.client.get("/api/v1/ai-coach/usage", headers=headers)

    assert response.json() == {"today_messages": 0, "daily_limit": 30}


# --- settings ---


async def test_a_bad_saved_coach_value_keeps_its_default(api: Api) -> None:
    saved = COACH_DEFAULTS | {"daily_messages": 0, "monthly_budget_inr": 1000}
    await save_config(api, ConfigKey.COACH, saved)

    async with api.db() as session:
        limits = await MetaService(session, api.app.state.configuration).coach_limits()

    assert limits.daily_messages == 30  # under the floor: the default
    assert limits.monthly_budget_inr == 1000  # valid: kept


async def test_a_fixed_reply_cap_below_its_range_keeps_the_default(api: Api) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.COACH, COACH_DEFAULTS | {"fixed_replies_per_day": 1})

    responses = [
        await coach_chat(api.client, headers, key=f"k{number}", message="I have chest pain")
        for number in range(3)
    ]

    assert all(sse_events(r.text)[0][1]["conversation_id"] for r in responses)  # all three stored


# --- the key ---


async def test_the_ai_key_and_the_prompt_never_show_in_logs_or_responses(
    api: Api, premium: None, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    key = "gsk_test-only-coach-key-0123456789"
    headers = await signed_in(api)
    configure_logging("debug")  # the libraries' debug lines would hold the request
    capsys.readouterr()
    # The real Groq client, pointed at a closed local port: it fails without leaving this machine.
    api.app.state.ai = GroqAI(SecretStr(key), "openai/gpt-oss-120b", base_url="http://127.0.0.1:9")

    response = await coach_chat(api.client, headers, message=QUESTION)

    assert sse_events(response.text)[-1] == ("error", {"code": "unavailable"})
    assert key not in response.text
    logged = capsys.readouterr()
    configure_logging(settings.log_level)
    # Groq's and httpx's debug lines would hold the request body (the prompt) and its headers.
    for secret in (key, QUESTION, "Experience: not set"):
        assert secret not in logged.out + logged.err
    assert key not in repr(api.app.state.ai.chat)


async def test_langsmith_tracing_stays_off_even_if_switched_on_later(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ai_client(settings)  # at app start
    monkeypatch.setenv("LANGSMITH_TRACING", "true")

    assert langsmith.utils.tracing_is_enabled() is False
