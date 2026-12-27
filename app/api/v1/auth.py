from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse

from app.api.deps import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    REFRESH_COOKIE,
    AuthServiceDep,
    ClientIp,
    CurrentUser,
    GoogleSignInServiceDep,
    SessionToken,
    check_csrf,
    current_user,
    rate_limit,
)
from app.core.errors import AppError
from app.core.messages import ErrorCode
from app.core.security import new_csrf_token
from app.schemas.auth import (
    AdminSession,
    Challenge,
    ChangeEmailRequest,
    ChangePasswordRequest,
    ConfirmEmailRequest,
    EmailRequest,
    GoogleSignInRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    SignedIn,
    Tokens,
    VerificationSent,
    VerifyEmailRequest,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
# The refresh cookie only travels to the auth endpoints.
REFRESH_COOKIE_PATH = router.prefix


@router.post("/register", status_code=202)
async def register(body: RegisterRequest, auth: AuthServiceDep, ip: ClientIp) -> VerificationSent:
    await auth.register(body, ip)
    return VerificationSent()


@router.post("/verify-email")
async def verify_email(body: VerifyEmailRequest, auth: AuthServiceDep, ip: ClientIp) -> SignedIn:
    return await auth.verify_email(body, ip)


@router.post("/verify-email/resend", status_code=202)
async def resend_verification(body: EmailRequest, auth: AuthServiceDep, ip: ClientIp) -> VerificationSent:
    await auth.resend_verification(body.email, ip)
    return VerificationSent()


@router.post("/login")
async def login(body: LoginRequest, auth: AuthServiceDep, ip: ClientIp) -> SignedIn:
    return await auth.login(body.email, body.password, ip)


@router.get("/google/start", status_code=302, response_class=RedirectResponse)
async def google_start(
    challenge: Annotated[Challenge, Query()], google: GoogleSignInServiceDep, ip: ClientIp
) -> str:
    """The app opens this in the phone's browser. On to Google's account page."""
    return await google.start(challenge, ip)


@router.get("/google/callback", status_code=302, response_class=RedirectResponse)
async def google_callback(
    google: GoogleSignInServiceDep,
    state: Annotated[str, Query(max_length=128)] = "",
    code: Annotated[str | None, Query(max_length=2048)] = None,
    error: Annotated[str | None, Query(max_length=128)] = None,
) -> str:
    """Google sends the browser here (GOOGLE_REDIRECT_URL). Back to the app with `code` or `error`."""
    return await google.finish(state, code, error)


@router.post("/google")
async def google_sign_in(body: GoogleSignInRequest, google: GoogleSignInServiceDep, ip: ClientIp) -> SignedIn:
    """The code the app got back, and the secret behind its `challenge`. Someone new gets 422
    `sign_up_needed` until `sign_up` says they are an adult and accept the terms."""
    return await google.sign_in(body, ip)


@router.post("/admin/login")
async def admin_login(
    body: LoginRequest, auth: AuthServiceDep, ip: ClientIp, response: Response
) -> AdminSession:
    """The sign-in lasts 7 days; `expires_at` is its end (the cookies last until then)."""
    session, tokens = await auth.admin_login(body.email, body.password, ip)
    set_session_cookies(response, tokens)
    return session


@router.post("/refresh", response_model=Tokens, responses={204: {"description": "Admin: new cookies"}})
async def refresh(
    request: Request, auth: AuthServiceDep, body: RefreshRequest | None = None
) -> Tokens | Response:
    """Phone: refresh token in the body → new pair in the body. Admin: `wiq_rt` cookie → new cookies, 204."""
    if body and body.refresh_token:
        return await auth.refresh(body.refresh_token)
    cookie = request.cookies.get(REFRESH_COOKIE)
    if not cookie:
        raise AppError(ErrorCode.UNAUTHENTICATED)
    check_csrf(request)
    response = Response(status_code=204)
    set_session_cookies(response, await auth.refresh(cookie))
    return response


@router.post("/logout", status_code=204)
async def logout(token: SessionToken, auth: AuthServiceDep, response: Response) -> None:
    """Ends this sign-in (the access token's `fam`), even when the access token has expired."""
    await auth.logout(token)
    for name, path in ((ACCESS_COOKIE, "/"), (REFRESH_COOKIE, REFRESH_COOKIE_PATH), (CSRF_COOKIE, "/")):
        response.delete_cookie(name, path=path, secure=True, httponly=name != CSRF_COOKIE, samesite="strict")


@router.post("/password/forgot", status_code=202)
async def forgot_password(body: EmailRequest, auth: AuthServiceDep, ip: ClientIp) -> None:
    await auth.forgot_password(body.email, ip)


@router.post("/password/reset", status_code=204)
async def reset_password(body: ResetPasswordRequest, auth: AuthServiceDep, ip: ClientIp) -> None:
    await auth.reset_password(body.email, body.code, body.new_password, ip)


@router.post(
    "/password/change",
    response_model=Tokens,
    responses={204: {"description": "Admin: new cookies"}},
    # current_user first, so the limit is per person: 5 a minute.
    dependencies=[Depends(current_user), Depends(rate_limit("password_change", 5, 60))],
)
async def change_password(
    request: Request,
    body: ChangePasswordRequest,
    caller: CurrentUser,
    auth: AuthServiceDep,
    ip: ClientIp,
) -> Tokens | Response:
    """This device stays signed in with a new pair of the same client (phone or admin). Bearer: the pair in
    the body. Cookies: new cookies, 204."""
    new_tokens = await auth.change_password(caller, body.current_password, body.new_password, ip)
    if "Authorization" in request.headers:
        return new_tokens
    response = Response(status_code=204)
    set_session_cookies(response, new_tokens)
    return response


@router.post(
    "/email/change",
    status_code=202,
    dependencies=[Depends(current_user), Depends(rate_limit("email_change", 5, 60))],
)
async def change_email(
    body: ChangeEmailRequest, caller: CurrentUser, auth: AuthServiceDep, ip: ClientIp
) -> VerificationSent:
    """Emails a code to the new address."""
    await auth.request_email_change(caller.user, body.new_email, body.password, ip)
    return VerificationSent()


@router.post("/email/change/confirm", status_code=204)
async def confirm_email_change(
    body: ConfirmEmailRequest, caller: CurrentUser, auth: AuthServiceDep, ip: ClientIp
) -> None:
    await auth.confirm_email_change(caller.user, body.new_email, body.code, ip)


def set_session_cookies(response: Response, tokens: Tokens) -> None:
    """httpOnly session cookies plus a readable CSRF cookie the admin echoes in `X-CSRF-Token`. They last
    as long as the sign-in, whichever client it is (a phone token may come by cookie too)."""
    refresh_max_age = max(0, int((tokens.ends_at - datetime.now(UTC)).total_seconds()))
    response.set_cookie(
        ACCESS_COOKIE,
        tokens.access_token,
        max_age=tokens.access_expires_in,
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        tokens.refresh_token,
        max_age=refresh_max_age,
        path=REFRESH_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )
    response.set_cookie(
        CSRF_COOKIE, new_csrf_token(), max_age=refresh_max_age, path="/", secure=True, samesite="strict"
    )
