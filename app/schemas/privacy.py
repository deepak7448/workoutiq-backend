"""Data export and account deletion (API.md §16)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.schemas.auth import GoogleProof, Password
from app.schemas.subscriptions import Store


class DataExport(BaseModel):
    id: uuid.UUID
    status: Literal["queued", "building", "ready", "failed", "expired"]
    # A 5-minute link to the zip while `ready`; ask again for a fresh one until `expires_at`.
    download_url: str | None
    expires_at: datetime | None
    created_at: datetime


class AccountDeletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: Password | None = None  # required while the account has one
    google: GoogleProof | None = None  # instead of it, for an account made with Google
    confirm: Literal["DELETE"]  # the word the person typed


class AccountDeletion(BaseModel):
    """202: sign-in has ended and the data goes within minutes. A store subscription that still renews keeps
    billing until the person cancels it in that store (we can't): the app says so when this isn't null."""

    store_subscription: Store | None
