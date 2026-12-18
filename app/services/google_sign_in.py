"""Sign in with Google (ARCHITECTURE §6.1, DECISIONS D-7).

1. The app opens `start` in the browser with the SHA-256 of a secret it keeps; we send the browser to Google.
2. Google sends the browser to `finish`; we learn who it is and open the app again with a one-time code.
3. The app posts that code and its secret. Another app that caught the link has no secret, so can't use it.
"""

import hashlib
import json
import secrets
from base64 import urlsafe_b64encode
from dataclasses import asdict
from urllib.parse import urlencode

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.google_id import GoogleAccount, GoogleRefused, GoogleSignIn, GoogleUnavailable
from app.core.errors import AppError
from app.core.messages import ErrorCode
from app.models.auth import User
from app.repositories import identities, users
from app.schemas.auth import GoogleProof, GoogleSignInRequest, SignedIn, SignUpTerms
from app.services import rate_limit
from app.services.auth import LOGIN_PER_IP, AuthService

GOOGLE = "google"
# Opens the app (AndroidManifest.xml CallbackActivity). Fixed, so the browser can't be sent anywhere else.
APP_LINK = "com.workoutiq.app://google"
# To choose an account at Google, and again to read and tick the terms.
STEP_TTL_S = 600


def challenge_of(verifier: str) -> str:
    """PKCE S256 (RFC 7636)."""
    return urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def app_link(**params: str) -> str:
    return f"{APP_LINK}?{urlencode(params)}"


class GoogleSignInService:
    def __init__(self, session: AsyncSession, auth: AuthService, google: GoogleSignIn | None) -> None:
        self.session = session
        self.auth = auth
        self.redis = auth.redis
        self.google = google

    # --- in the browser: every answer is an address to go to, and a failure goes back to the app ---

    async def start(self, app_challenge: str, ip: str) -> str:
        if self.google is None:
            return app_link(error=ErrorCode.UNAVAILABLE)
        try:
            await rate_limit.enforce(self.redis, f"google_start:{ip}", *LOGIN_PER_IP)
        except AppError as refused:
            return app_link(error=refused.code)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        step = {"app_challenge": app_challenge, "verifier": verifier}
        await self.redis.set(f"google:state:{state}", json.dumps(step), ex=STEP_TTL_S)
        return self.google.page(state, challenge_of(verifier))

    async def finish(self, state: str, code: str | None, error: str | None) -> str:
        step = await self.redis.getdel(f"google:state:{state}")
        if step is None or self.google is None:
            return app_link(error=ErrorCode.GOOGLE_SIGN_IN_FAILED)
        if error == "access_denied":
            return app_link(error="cancelled")
        step = json.loads(step)
        try:
            account = await self.google.account(code or "", step["verifier"])
        except GoogleRefused:
            return app_link(error=ErrorCode.GOOGLE_SIGN_IN_FAILED)
        except GoogleUnavailable:
            return app_link(error=ErrorCode.UNAVAILABLE)
        app_code = secrets.token_urlsafe(32)
        known = {"app_challenge": step["app_challenge"], "account": asdict(account)}
        await self.redis.set(f"google:code:{app_code}", json.dumps(known), ex=STEP_TTL_S)
        return app_link(code=app_code)

    # --- from the app ---

    async def sign_in(self, data: GoogleSignInRequest, ip: str) -> SignedIn:
        await rate_limit.enforce(self.redis, f"google:{ip}", *LOGIN_PER_IP)
        account = await self.account_of(data)
        user = await identities.user_of(self.session, GOOGLE, account.subject)
        if user is None:
            user = await self.link(account, data.sign_up)
        if user.status == "deleted":
            raise AppError(ErrorCode.GOOGLE_SIGN_IN_FAILED)  # closed, its purge still running
        self.auth.ensure_not_suspended(user)
        await self.use_up(data)
        return await self.auth.sign_in(user)

    async def account_of(self, proof: GoogleProof) -> GoogleAccount:
        """Whose the code is. It works until `use_up`, so someone new can read the terms in between."""
        known = await self.redis.get(f"google:code:{proof.code}")
        if known is None:
            raise AppError(ErrorCode.GOOGLE_SIGN_IN_FAILED)
        known = json.loads(known)
        if not secrets.compare_digest(challenge_of(proof.verifier), known["app_challenge"]):
            await self.use_up(proof)
            raise AppError(ErrorCode.GOOGLE_SIGN_IN_FAILED)
        return GoogleAccount(**known["account"])

    async def use_up(self, proof: GoogleProof) -> None:
        await self.redis.delete(f"google:code:{proof.code}")

    async def link(self, account: GoogleAccount, sign_up: SignUpTerms | None) -> User:
        """The first time with this Google account: it joins the account with its email, or makes one once the
        person has confirmed their age and the terms. Only for a mailbox Google runs: at another provider the
        address may have a new owner by now. That refusal is the same whether or not it has an account."""
        if not account.owns_email:
            raise AppError(ErrorCode.GOOGLE_EMAIL_UNSUPPORTED)
        user = await users.get_by_email(self.session, account.email)
        if user is None or users.is_unfinished_sign_up(user):
            if sign_up is None:
                raise AppError(ErrorCode.SIGN_UP_NEEDED)
            user = user or await users.create(self.session, account.email)
            await self.auth.confirm_sign_up(user, sign_up)
        if user.status == "active":
            await identities.link(self.session, user.id, GOOGLE, account.subject)
            await self.auth.audit_self(user, "google.link")
        return user

    async def check_own_google(self, user: User, proof: GoogleProof) -> None:
        """A signed-in person without a password confirming it is them."""
        account = await self.account_of(proof)
        await self.use_up(proof)
        owner = await identities.user_of(self.session, GOOGLE, account.subject)
        if owner is None or owner.id != user.id:
            raise AppError(ErrorCode.GOOGLE_OTHER_ACCOUNT)
