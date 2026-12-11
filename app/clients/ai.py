"""The coach's language model behind one small interface (DECISIONS D-2: Groq through LangChain), so the
provider can change without touching the coach.

`stream` yields the answer's text piece by piece, then one `Usage` with the tokens the provider counted.
"""

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Literal, Protocol

import langsmith
from langchain_groq import ChatGroq
from pydantic import SecretStr

from app.core.config import Settings

# ("system" | "user" | "assistant", text). LangChain reads these tuples as plain messages (no templating).
Message = tuple[Literal["system", "user", "assistant"], str]
# Longer than any 2,000-token answer takes; one retry covers a dropped connection before the first token.
TIMEOUT_S = 60
MAX_RETRIES = 1


@dataclass(frozen=True)
class Usage:
    tokens_in: int
    tokens_out: int


class CoachAI(Protocol):
    model: str

    def stream(self, messages: list[Message], max_tokens: int) -> AsyncGenerator[str | Usage]: ...


class GroqAI:
    def __init__(self, api_key: SecretStr, model: str, base_url: str | None = None) -> None:
        self.model = model
        self.chat = ChatGroq(
            model_name=model, api_key=api_key, base_url=base_url, timeout=TIMEOUT_S, max_retries=MAX_RETRIES
        )

    async def stream(self, messages: list[Message], max_tokens: int) -> AsyncGenerator[str | Usage]:
        usage = None
        async for chunk in self.chat.astream(messages, max_tokens=max_tokens):
            if chunk.text:
                yield chunk.text
            # Groq sends the counts with the last chunk.
            if chunk.usage_metadata:
                usage = chunk.usage_metadata
        if usage:
            yield Usage(tokens_in=usage["input_tokens"], tokens_out=usage["output_tokens"])


class FakeAI:
    """No network: dev without AI_API_KEY, and the tests. Its answer says it is fake, and its token counts
    are character counts."""

    model = "fake"
    pieces = ("Fake coach answer ", "(no AI key is set).")

    async def stream(self, messages: list[Message], max_tokens: int) -> AsyncGenerator[str | Usage]:
        for piece in self.pieces:
            yield piece
        yield Usage(tokens_in=sum(len(text) for _, text in messages), tokens_out=sum(map(len, self.pieces)))


def ai_client(settings: Settings) -> CoachAI | None:
    """None = the coach can't run here (503 `coach_disabled`)."""
    # Settings already refuse the tracing env vars; this also turns LangSmith off in code, so nothing can
    # switch it on later and send coach chats there (ARCHITECTURE §18).
    langsmith.configure(enabled=False)
    if settings.ai_api_key and settings.ai_model:
        return GroqAI(settings.ai_api_key, settings.ai_model)
    if settings.env in ("dev", "test"):
        return FakeAI()
    return None
