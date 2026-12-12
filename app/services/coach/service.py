"""The AI coach (API.md §13, ARCHITECTURE §16).

A chat is checked and its question saved before anything is streamed, so every refusal is a normal error
response. Self-harm, red-flag and safety messages come first: on any plan, and also with the coach switched
off, they get coach.json's fixed reply without the model and are never refused (no rate limit, cap or budget).
Up to `coach.fixed_replies_per_day` of them are stored per person and day; past that the reply still streams
but nothing is saved. Otherwise the person needs Premium, the coach must be on, the per-minute limit and the
month's budget not reached; one answer is counted for the day, and the model's answer streams as events. The
answer is saved when it ends, also when the phone hangs up halfway (what was sent is kept).
"""

import uuid
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import anyio
import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai import CoachAI, Message, Usage
from app.core.errors import AppError, field_error, rate_limited
from app.core.i18n import Language
from app.core.instants import utc_today
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import KeysetPage, KeysetParams
from app.models.auth import User
from app.repositories import coach as repo
from app.schemas.coach import ChatRequest, CoachMessage, CoachUsage, Conversation
from app.schemas.meta import CoachLimits
from app.services import rate_limit
from app.services.coach.context import person_context
from app.services.coach.guard import CoachRules, FixedKind
from app.services.coach.prompt import chat_messages
from app.services.meta import MetaService
from app.services.users import require_premium

log = structlog.get_logger()

# An SSE event: its name (`meta`, `delta`, `done`, `error`) and JSON data.
Event = tuple[str, dict[str, Any]]
# Earlier model messages of the conversation sent with a new one (3 questions and answers): enough for a
# follow-up, and it bounds the input tokens.
HISTORY_MESSAGES = 6
MAX_CONTENT_CHARS = 8000  # coach_messages.content CHECK
TITLE_CHARS = 80  # coach_conversations.title CHECK
TOKENS_PER_PRICE = 1_000_000  # prices are per million tokens
# ARCHITECTURE §9: model answers per person per minute, on top of the daily cap. Fixed replies skip it, so an
# emergency reply never gets 429; the fixed-reply daily cap bounds what they store.
CHAT_PER_MINUTE = 10


def answer_cost(usage: Usage, limits: CoachLimits) -> Decimal:
    rupees = usage.tokens_in * limits.price_per_mtok_in_inr + usage.tokens_out * limits.price_per_mtok_out_inr
    return Decimal(rupees) / TOKENS_PER_PRICE


def worst_case_usage(messages: list[Message], sent: list[str], limits: CoachLimits) -> Usage:
    """When the provider's count never came (the phone hung up, or the provider failed): at least one token
    per character in, and a full answer out if anything was sent, so the budget errs on the safe side. A
    hang-up before the first piece counts no output tokens: the provider's bill for it isn't known here."""
    return Usage(
        tokens_in=sum(len(text) for _, text in messages), tokens_out=limits.max_output_tokens if sent else 0
    )


def seconds_until_tomorrow(now: datetime) -> int:
    tomorrow = datetime.combine(now.date() + timedelta(days=1), time(), UTC)
    return int((tomorrow - now).total_seconds()) + 1


@dataclass(frozen=True)
class PendingAnswer:
    """A model answer about to stream: who asked, where it is saved, and what the model gets."""

    ai: CoachAI
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    question_id: uuid.UUID
    id: uuid.UUID
    day: date  # the UTC day its message was counted on
    messages: list[Message]
    limits: CoachLimits


def meta_event(conversation_id: uuid.UUID | None, message_id: uuid.UUID | None) -> Event:
    """Both None: a fixed reply past the day's stored ones, which isn't saved."""
    ids = {"conversation_id": conversation_id, "message_id": message_id}
    return "meta", {name: str(value) if value else None for name, value in ids.items()}


async def answer_events(
    conversation_id: uuid.UUID | None, answer_id: uuid.UUID | None, kind: str, text: str, tokens: int
) -> AsyncGenerator[Event]:
    """A whole answer at once: a fixed reply, or a saved answer sent again for a repeated Idempotency-Key."""
    yield meta_event(conversation_id, answer_id)
    if text:
        yield "delta", {"text": text}
    if kind == "error":
        yield "error", {"code": ErrorCode.UNAVAILABLE}
    else:
        yield "done", {"kind": kind, "tokens": tokens}


class CoachService:
    def __init__(
        self, session: AsyncSession, redis: Redis, ai: CoachAI | None, rules: CoachRules, meta: MetaService
    ) -> None:
        self.session = session
        self.redis = redis
        self.ai = ai
        self.rules = rules
        self.meta = meta
        # The model answer this request is about to stream, until its stream starts (see `finish`).
        self.unstarted: PendingAnswer | None = None

    async def chat(
        self, user: User, request: ChatRequest, lang: Language, answer_id: uuid.UUID
    ) -> AsyncGenerator[Event]:
        question = self.question(request, lang)
        fixed = self.rules.fixed_kind(question)
        if fixed:
            return await self.fixed_reply(user, request, question, fixed, lang, answer_id)

        await require_premium(self.meta, user.id)
        ai = await self.running_ai()
        await rate_limit.enforce(self.redis, f"coach:{user.id}", CHAT_PER_MINUTE, 60)
        limits = await self.meta.coach_limits()
        day = utc_today()
        if await repo.month_spend(self.session, day.replace(day=1)) >= limits.monthly_budget_inr:
            raise AppError(ErrorCode.COACH_QUOTA_REACHED)
        conversation_id = await self.conversation_id(user.id, request.conversation_id, question[:TITLE_CHARS])
        if not await repo.take_message(self.session, user.id, day, limits.daily_messages):
            wait_s = seconds_until_tomorrow(datetime.now(UTC))
            raise AppError(
                ErrorCode.COACH_DAILY_LIMIT,
                params={"daily_limit": limits.daily_messages, "retry_after_s": wait_s},
                headers={"Retry-After": str(wait_s)},
            )
        history = await repo.model_history(self.session, user.id, conversation_id, HISTORY_MESSAGES)
        context = await person_context(self.session, user.id, datetime.now(UTC))
        question_id = uuid.uuid4()
        await repo.add_message(
            self.session,
            id=question_id,
            conversation_id=conversation_id,
            user_id=user.id,
            role="user",
            # `error` until its answer is kept (keep_answer), so a stream that never ran (the phone hung up
            # first) leaves no lone question in the model's history.
            kind="error",
            prompt_id=request.prompt_id,
            content=question,
        )
        # Nothing stays open while the model answers: the connection goes back to the pool.
        await self.session.commit()
        messages = chat_messages(context, history, question, lang)
        answer = PendingAnswer(ai, user.id, conversation_id, question_id, answer_id, day, messages, limits)
        self.unstarted = answer
        return self.model_events(answer)

    async def fixed_reply(
        self,
        user: User,
        request: ChatRequest,
        question: str,
        kind: FixedKind,
        lang: Language,
        answer_id: uuid.UUID,
    ) -> AsyncGenerator[Event]:
        """Saved like any chat, so it shows in the person's list (free users' too), up to the day's cap."""
        reply = self.rules.replies[lang][kind]
        limits = await self.meta.coach_limits()
        # Never refused (decision A): a conversation that is gone or someone else's gets a new one, not a 404.
        # Locked before the day's count, in the same order as a model answer (conversation, then usage).
        requested = request.conversation_id
        if requested and not await repo.lock_conversation(self.session, user.id, requested):
            requested = None
        if not await repo.take_fixed_reply(self.session, user.id, utc_today(), limits.fixed_replies_per_day):
            # Ends the transaction (nothing was written); a rollback would expire the loaded user.
            await self.session.commit()
            return answer_events(None, None, kind, reply, 0)
        # User decision E: a self-harm message's words are never stored, not even as the title.
        if kind == "self_harm":
            question, title = "", None
        else:
            title = question[:TITLE_CHARS]
        conversation_id = requested or await repo.add_conversation(self.session, user.id, title)
        owner = {"conversation_id": conversation_id, "user_id": user.id, "kind": kind}
        await repo.add_message(
            self.session, **owner, role="user", prompt_id=request.prompt_id, content=question
        )
        await repo.add_message(self.session, **owner, id=answer_id, role="assistant", content=reply)
        await repo.touch_conversation(self.session, conversation_id)
        await self.session.commit()
        return answer_events(conversation_id, answer_id, kind, reply, 0)

    async def model_events(self, answer: PendingAnswer) -> AsyncGenerator[Event]:
        self.unstarted = None  # from here on, the end of this generator saves or refunds the answer
        yield meta_event(answer.conversation_id, answer.id)
        sent: list[str] = []
        usage: Usage | None = None
        failed = False
        try:
            # aclosing: a hang-up closes the provider's stream (its HTTP request) right away too.
            async with aclosing(answer.ai.stream(answer.messages, answer.limits.max_output_tokens)) as pieces:
                async for piece in pieces:
                    if isinstance(piece, Usage):
                        usage = piece
                        continue
                    sent.append(piece)
                    yield "delta", {"text": piece}
        except Exception as exc:  # any provider failure ends this answer; the next message tries again
            failed = True
            # The type only: a provider's message can quote the request.
            log.warning("coach_answer_failed", error_type=type(exc).__name__)
        finally:
            # Runs when the phone hangs up mid-answer too: the stream is closed, and the shield lets the
            # save finish.
            with anyio.CancelScope(shield=True):
                counted = usage or worst_case_usage(answer.messages, sent, answer.limits)
                saved = await self.save_answer(answer, "".join(sent), counted, failed=failed)
        if failed or not sent or not saved:
            yield "error", {"code": ErrorCode.UNAVAILABLE}
        else:
            yield "done", {"kind": "model", "tokens": counted.tokens_out}

    async def save_answer(self, answer: PendingAnswer, text: str, usage: Usage, *, failed: bool) -> bool:
        """False when it couldn't be saved (the stream then ends with `error`, never cut off)."""
        try:
            await self.charge(answer, usage, refund=not text)
            await self.keep_answer(answer, text, usage, failed=failed)
        except Exception as exc:
            await self.session.rollback()
            log.error("coach_answer_not_saved", error_type=type(exc).__name__)
            return False
        log.info("coach_answer", failed=failed, tokens_in=usage.tokens_in, tokens_out=usage.tokens_out)
        return True

    async def charge(self, answer: PendingAnswer, usage: Usage, *, refund: bool) -> None:
        """Committed on its own: the provider is owed for the answer even if the chat is deleted meanwhile.
        An answer without a word (a failure or a hang-up before it) gives the day's message back."""
        tokens = usage.tokens_in + usage.tokens_out
        cost = answer_cost(usage, answer.limits)
        await repo.add_usage(self.session, answer.user_id, answer.day, -1 if refund else 0, tokens, cost)
        await self.session.commit()

    async def keep_answer(self, answer: PendingAnswer, text: str, usage: Usage, *, failed: bool) -> None:
        """Nothing to keep without a word; the question then stays `error`, out of the model's history."""
        if not text:
            return
        if not await repo.lock_conversation(self.session, answer.user_id, answer.conversation_id):
            return  # deleted during the answer (from another phone): nothing to keep it in
        await repo.add_message(
            self.session,
            id=answer.id,
            conversation_id=answer.conversation_id,
            user_id=answer.user_id,
            role="assistant",
            kind="error" if failed else "model",
            content=text[:MAX_CONTENT_CHARS],
            model=answer.ai.model,
            tokens_in=usage.tokens_in,
            tokens_out=usage.tokens_out,
        )
        if not failed:
            await repo.set_kind(self.session, answer.question_id, "model")
        await repo.touch_conversation(self.session, answer.conversation_id)
        await self.session.commit()

    async def finish(self, user_id: uuid.UUID, answer_id: uuid.UUID) -> bool:
        """After the response, also when the phone hung up before the stream started (then the generator never
        ran, so nothing else cleans up): a model answer that never started gives the day's message back (its
        question is still `error`). Returns whether the answer was stored, i.e. its Idempotency-Key has
        something to replay."""
        if self.unstarted is not None:
            answer, self.unstarted = self.unstarted, None
            await repo.add_usage(self.session, answer.user_id, answer.day, -1, 0, Decimal(0))
            await self.session.commit()
        return await repo.get_message(self.session, user_id, answer_id) is not None

    async def replay(self, user: User, answer_id: uuid.UUID) -> AsyncGenerator[Event]:
        """The answer first given for this Idempotency-Key and body, from the database."""
        answer = await repo.get_message(self.session, user.id, answer_id)
        if answer is None:
            raise rate_limited(1)  # the first request is still answering
        return answer_events(
            answer.conversation_id, answer.id, answer.kind, answer.content, answer.tokens_out or 0
        )

    async def running_ai(self) -> CoachAI:
        if self.ai is None or not await self.meta.coach_enabled():
            raise AppError(ErrorCode.COACH_DISABLED)
        return self.ai

    def question(self, request: ChatRequest, lang: Language) -> str:
        if request.message is not None:
            return request.message
        label = self.rules.prompt_labels[lang].get(request.prompt_id or "")
        if label is None:
            raise field_error("prompt_id", FieldError.FIELD_INVALID)
        return label

    async def conversation_id(
        self, user_id: uuid.UUID, requested: uuid.UUID | None, title: str | None
    ) -> uuid.UUID:
        if requested is None:
            return await repo.add_conversation(self.session, user_id, title)
        # Locked until the commit, so a delete from another phone can't remove it under the new messages.
        if not await repo.lock_conversation(self.session, user_id, requested):
            raise AppError(ErrorCode.NOT_FOUND)
        return requested

    async def usage(self, user: User) -> CoachUsage:
        await require_premium(self.meta, user.id)
        limits = await self.meta.coach_limits()
        today = await repo.messages_on(self.session, user.id, utc_today())
        return CoachUsage(today_messages=today, daily_limit=limits.daily_messages)

    async def conversations(self, user: User, params: KeysetParams) -> KeysetPage[Conversation]:
        rows = await repo.conversations_page(self.session, user.id, params)
        items = [Conversation.model_validate(row, from_attributes=True) for row in rows.items]
        return KeysetPage(items=items, next_cursor=rows.next_cursor)

    async def messages(
        self, user: User, conversation_id: uuid.UUID, params: KeysetParams
    ) -> KeysetPage[CoachMessage]:
        if not await repo.owns_conversation(self.session, user.id, conversation_id):
            raise AppError(ErrorCode.NOT_FOUND)
        rows = await repo.messages_page(self.session, user.id, conversation_id, params)
        items = [CoachMessage.model_validate(row, from_attributes=True) for row in rows.items]
        return KeysetPage(items=items, next_cursor=rows.next_cursor)

    async def delete(self, user_id: uuid.UUID, conversation_id: uuid.UUID) -> None:
        """Any plan. 204 also when already gone."""
        await repo.delete_conversation(self.session, user_id, conversation_id)
        await self.session.commit()

    async def delete_all(self, user_id: uuid.UUID) -> None:
        """`DELETE /v1/me/coach-chats`. An answer streaming meanwhile is then not kept, as with one chat."""
        await repo.delete_conversations(self.session, user_id)
        await self.session.commit()
