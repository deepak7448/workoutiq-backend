"""Account deletion (API.md §16, ARCHITECTURE §18): the account closes at once, then `purge_account` erases
every row and file of the person.

Closing: status `deleted` (sign-in, refresh and every request refused from now on), a running export failed,
the sign-in ended, a `deletion_log` row and an audit row; then the purge is queued and the account's address
gets a notice (user decision 2026-12-12). The daily sweep (services/retention.py) runs any purge that
didn't finish. The purge deletes the `users` row, whose foreign keys cascade to everything the person owns,
then their files and remembered request hashes, and marks the `deletion_log` row purged."""

import uuid
from datetime import UTC, datetime

import structlog
from arq.connections import ArqRedis
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.email import EmailMessage
from app.clients.storage import Storage
from app.core.errors import AppError
from app.core.messages import ErrorCode
from app.core.redis_keys import delete_matching
from app.models.auth import User
from app.repositories import privacy as repo
from app.repositories import subscriptions
from app.schemas.privacy import AccountDeletion, AccountDeletionRequest
from app.services import audit
from app.services.auth import AuthService, Caller
from app.services.google_sign_in import GoogleSignInService

log = structlog.get_logger()

PURGE_ACCOUNT_JOB = "purge_account"


async def close_account(session: AsyncSession, user: User) -> None:
    """In the caller's transaction; the caller then calls `finish_closing`, which commits."""
    user.status = "deleted"
    user.deleted_at = datetime.now(UTC)
    await repo.log_deletion(session, user.id)
    # Its build then keeps no file and sends no email (ExportService.finish).
    await repo.fail_running_exports(session, user.id)


async def finish_closing(auth: AuthService, queue: ArqRedis, user: User) -> None:
    """Commits the close and ends the sign-in, queues the purge and sends the deletion notice to the address
    the account had. The notice holds no data of the person's, only where to write if it wasn't them."""
    address = user.email
    await auth.end_session(user)  # commits, then ends the access tokens
    await queue_purge(queue, user.id)
    contact = await auth.meta.grievance_contact()
    params = {"support_email": contact.email if contact else ""}
    await auth.send_quietly(EmailMessage(to=address, template="account_deleted", params=params))


async def queue_purge(queue: ArqRedis, user_id: uuid.UUID) -> None:
    """After the commit. If Redis is down the account is already closed, and the daily sweep purges it."""
    try:
        await queue.enqueue_job(PURGE_ACCOUNT_JOB, str(user_id), _job_id=f"{PURGE_ACCOUNT_JOB}:{user_id}")
    except RedisError as exc:
        log.warning("purge_not_queued", error_type=type(exc).__name__)


async def purge_account(session: AsyncSession, storage: Storage, redis: Redis, user_id: uuid.UUID) -> None:
    """Idempotent: a second run finds nothing left to delete. The staging files go before the rows, which are
    the only record of their keys; the person's folders go after them, so a file deletion that fails leaves
    the log unpurged and the nightly sweep tries the files again."""
    staging = await repo.staging_keys(session, user_id)
    await session.commit()  # no transaction open while storage is called
    await storage.delete(*staging)  # under `staging/`; the bucket's 1-day rule is the backstop
    await repo.erase_account(session, user_id)
    await session.commit()
    await storage.delete_prefix(f"users/{user_id}/")  # photos and the avatar
    await storage.delete_prefix(f"exports/{user_id}/")
    for pattern in (f"idem:{user_id}:*", f"ik:{user_id}:*"):  # replay hashes (ARCHITECTURE §8)
        await delete_matching(redis, pattern)
    await repo.mark_purged(session, user_id)
    await audit.record(
        session,
        actor_user_id=None,
        actor_role="system",
        action="account.purge",
        target_type="user",
        target_id=str(user_id),
    )
    await session.commit()


class AccountDeletionService:
    def __init__(
        self, session: AsyncSession, auth: AuthService, google: GoogleSignInService, queue: ArqRedis
    ) -> None:
        self.session = session
        self.auth = auth
        self.google = google
        self.queue = queue

    async def delete_own(self, caller: Caller, data: AccountDeletionRequest, ip: str) -> AccountDeletion:
        """`DELETE /v1/me`. The last active admin can't delete their account (409 `last_admin`): nobody could
        sign in to the admin site after them."""
        user = caller.user
        if user.password_hash is None and data.google:
            await self.google.check_own_google(user, data.google)
        else:
            await self.auth.check_own_password(user, data.password, ip, "password")
        if caller.role == "admin" and await repo.active_admins_for_update(self.session) == [user.id]:
            raise AppError(ErrorCode.CONFLICT, details={"reason": "last_admin"})
        store = await subscriptions.renewing_store(self.session, user.id)
        await close_account(self.session, user)
        await audit.record(
            self.session,
            actor_user_id=user.id,
            actor_role=caller.role,
            action="account.delete",
            target_type="user",
            target_id=str(user.id),
        )
        await finish_closing(self.auth, self.queue, user)
        return AccountDeletion(store_subscription=store)
