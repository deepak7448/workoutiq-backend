"""The AI coach (API.md §13): a streamed chat, its conversations, and today's usage."""

import json
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from typing import Annotated

from fastapi import APIRouter, Depends, Path
from sse_starlette import EventSourceResponse
from starlette.background import BackgroundTask

from app.api.deps import (
    CoachServiceDep,
    CurrentUser,
    IdempotencyKey,
    Lang,
    RedisDep,
    current_user,
    personal_reads,
    sync_limit,
)
from app.api.idempotency import claim_key, keep_key, release_key
from app.core.pagination import KeysetPage, KeysetParams
from app.schemas.coach import ChatRequest, CoachMessage, CoachUsage, Conversation
from app.services.coach.service import Event

router = APIRouter(prefix="/api/v1/ai-coach", tags=["coach"], dependencies=[Depends(current_user)])

# `{id}` in the paths, as API.md writes them.
ConversationId = Annotated[uuid.UUID, Path(alias="id")]


async def sse(events: AsyncGenerator[Event]) -> AsyncIterator[dict[str, str]]:
    """When the phone hangs up, sse-starlette closes this generator; `aclosing` passes that on to `events`,
    so the answer is saved before the request ends (not whenever the garbage collector gets to it)."""
    async with aclosing(events):
        async for name, data in events:
            yield {"event": name, "data": json.dumps(data, ensure_ascii=False)}


@router.post(
    "/chat",
    status_code=200,
    responses={
        200: {"description": "`meta`, `delta`… then `done` or `error`", "content": {"text/event-stream": {}}}
    },
)
async def chat(
    body: ChatRequest,
    idempotency_key: IdempotencyKey,
    caller: CurrentUser,
    coach: CoachServiceDep,
    redis: RedisDep,
    lang: Lang,
) -> EventSourceResponse:
    """Red-flag and safety messages get their fixed reply on any plan; a model answer is Premium. Refusals
    (403, 404, 422, 429 `coach_daily_limit`, 503 `coach_disabled` / `coach_quota_reached`) are normal error
    bodies; once the stream starts, a failure is an `error` event. The same Idempotency-Key and body again
    replay the saved answer."""
    answer_id = uuid.uuid4()
    body_json = body.model_dump_json()
    first = await claim_key(redis, caller.user.id, "coach", idempotency_key, body_json, str(answer_id))
    if first is not None:
        return EventSourceResponse(sse(await coach.replay(caller.user, uuid.UUID(first))))
    try:
        events = await coach.chat(caller.user, body, lang, answer_id)
    except Exception:
        await release_key(redis, caller.user.id, "coach", idempotency_key)
        raise

    user_id = caller.user.id  # read now: a rollback while saving would expire the loaded user

    async def finish() -> None:
        # A background task runs after every response, also when the phone hung up before the stream started.
        # The key is kept only when there is an answer to replay; otherwise (not saved: past the day's fixed
        # replies, the chat deleted meanwhile, no word sent) the same key may try again.
        if await coach.finish(user_id, answer_id):
            await keep_key(redis, user_id, "coach", idempotency_key)
        else:
            await release_key(redis, user_id, "coach", idempotency_key)

    return EventSourceResponse(sse(events), background=BackgroundTask(finish))


@router.get("/conversations", dependencies=[personal_reads])
async def list_conversations(
    caller: CurrentUser, coach: CoachServiceDep, page: Annotated[KeysetParams, Depends()]
) -> KeysetPage[Conversation]:
    """Any plan (fixed replies are saved for everyone). Latest activity first."""
    return await coach.conversations(caller.user, page)


@router.get("/conversations/{id}/messages", dependencies=[personal_reads])
async def list_messages(
    conversation_id: ConversationId,
    caller: CurrentUser,
    coach: CoachServiceDep,
    page: Annotated[KeysetParams, Depends()],
) -> KeysetPage[CoachMessage]:
    """Any plan. Newest first; another person's conversation → 404."""
    return await coach.messages(caller.user, conversation_id, page)


@router.delete("/conversations/{id}", status_code=204, dependencies=[sync_limit])
async def delete_conversation(
    conversation_id: ConversationId, caller: CurrentUser, coach: CoachServiceDep
) -> None:
    """Any plan. 204 also when already gone."""
    await coach.delete(caller.user.id, conversation_id)


@router.get("/usage", dependencies=[personal_reads])
async def usage(caller: CurrentUser, coach: CoachServiceDep) -> CoachUsage:
    """Premium. Model answers today (UTC) and the daily cap."""
    return await coach.usage(caller.user)
