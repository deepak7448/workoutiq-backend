"""The AI coach's chats and what they cost (DATA_MODEL §11). Private: only the owner reads them."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Index, Numeric, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UuidPk, max_length, one_of
from app.models.auth import owner_fk

ROLES = ("user", "assistant")
# coach.json's fixed-reply groups (`fixed_reply_order`): a matching message gets the group's reply, no model.
FIXED_KINDS = ("self_harm", "red_flag", "safety")
# How a message was answered: by the model, by a fixed reply, or not at all.
KINDS = ("model", *FIXED_KINDS, "error")


class CoachConversation(UuidPk, Timestamps, Base):
    __tablename__ = "coach_conversations"
    __table_args__ = (
        max_length("title", 80),
        # The conversation list: latest first, keyset on (updated_at, id).
        Index("ix_coach_conversations_user_id_updated_at_id", "user_id", "updated_at", "id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    title: Mapped[str | None] = mapped_column(Text)


class CoachMessage(UuidPk, Base):
    __tablename__ = "coach_messages"
    __table_args__ = (
        one_of("role", *ROLES),
        one_of("kind", *KINDS),
        max_length("prompt_id", 40),
        max_length("content", 8000),
        # A conversation's messages: latest first, keyset on (created_at, id).
        Index("ix_coach_messages_conversation_id_created_at_id", "conversation_id", "created_at", "id"),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("coach_conversations.id", ondelete="CASCADE")
    )
    # Indexed so deleting an account doesn't scan every message.
    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), index=True)
    role: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    prompt_id: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    tokens_in: Mapped[int | None]
    tokens_out: Mapped[int | None]
    # clock_timestamp, not now(): a question and its fixed reply are saved in one transaction and must still
    # come back in order.
    created_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())


class CoachUsageDaily(Base):
    """Per person and UTC day: model answers (the daily cap and `/usage`) and stored fixed replies (their own
    cap, `coach.fixed_replies_per_day`)."""

    __tablename__ = "coach_usage_daily"

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    messages: Mapped[int]
    fixed_replies: Mapped[int]
    tokens: Mapped[int]
    # At the prices in force when each answer ended (config `coach`), so a later price change doesn't
    # rewrite what was spent.
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(12, 4))


class CoachSpendMonthly(Base):
    """Everyone's coach cost per UTC month: the monthly budget. Not personal, so an account deletion leaves
    what was spent in the month's total."""

    __tablename__ = "coach_spend_monthly"

    month: Mapped[date] = mapped_column(primary_key=True)  # its first day
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(12, 4))
