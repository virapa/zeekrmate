"""Web UI authentication routes: /setup, /login, and /logout."""

from __future__ import annotations

import asyncio
import base64
import hmac
import secrets
from datetime import UTC, datetime
from urllib.parse import quote

import structlog
from fastapi import APIRouter, Depends, Form, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from zeekrmate.config import AppConfig
from zeekrmate.db.models import WebUser
from zeekrmate.i18n import parse_accept_language, translate
from zeekrmate.web.auth_security import (
    _PBKDF2_ITERATIONS,
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    extract_client_ip,
    hash_password,
    is_request_https,
    safe_next_path,
    validate_new_password,
    verify_password,
)
from zeekrmate.web.deps import (
    ConfigDep,
    DbDep,
    LoginLimiterDep,
    SecurityDep,
    _resolve_session_claims,
    base_template_context,
    ensure_global_settings,
    env_auth_configured,
    get_cached_global_settings,
    has_db_users,
    invalidate_global_settings_cache,
    require_csrf,
    require_web_auth,
    resolve_request_language,
    templates,
)

logger = structlog.get_logger(__name__)
router = APIRouter()

_DUMMY_SALT_B64 = base64.urlsafe_b64encode(b"zeekrmate-dummy!").rstrip(b"=").decode("ascii")
_DUMMY_DIGEST_B64 = base64.urlsafe_b64encode(b"\x00" * 32).rstrip(b"=").decode("ascii")
_DUMMY_HASH = f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${_DUMMY_SALT_B64}${_DUMMY_DIGEST_B64}"


_FALLBACK_SETUP_LOCK = asyncio.Lock()


def _ensure_csrf_scope(request: Request) -> tuple[str, bool]:
    existing = request.cookies.get(CSRF_COOKIE_NAME)
    if existing and len(existing) <= 128:
        request.state.csrf_scope = existing
        return existing, False
    nonce = secrets.token_urlsafe(24)
    request.state.csrf_scope = nonce
    return nonce, True


def _set_csrf_cookie(response: Response, scope: str, request: Request, cfg: AppConfig) -> None:
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=scope,
        max_age=3600,
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_request_https(request, cfg),
    )


def _set_session_cookie(response: Response, token: str, request: Request, cfg: AppConfig) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=max(60, int(cfg.web_session_ttl_s)),
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_request_https(request, cfg),
    )


@router.get("/setup", response_class=HTMLResponse)
async def setup_page(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
) -> Response:
    """Render first-run administrator setup form when no user is configured."""
    if not cfg.web_auth_enabled:
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    if env_auth_configured(cfg) or await has_db_users(db):
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)

    scope, is_new = _ensure_csrf_scope(request)
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings, use_accept_language=True)
    resp = templates.TemplateResponse(
        request,
        "setup.html",
        base_template_context(
            request,
            gsettings,
            lang=lang,
            error=request.query_params.get("error"),
        ),
    )
    if is_new:
        _set_csrf_cookie(resp, scope, request, cfg)
    return resp


@router.post("/setup", dependencies=[Depends(require_csrf)])
async def setup_submit(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    sec: SecurityDep,
    limiter: LoginLimiterDep,
    username: str = Form(...),
    password: str = Form(...),
    password_confirm: str = Form(...),
) -> Response:
    """Create the initial Web UI administrator account atomically."""
    if not cfg.web_auth_enabled:
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    if env_auth_configured(cfg) or await has_db_users(db):
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)

    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings, use_accept_language=True)

    client_ip = extract_client_ip(request, trusted_proxy_hops=cfg.trusted_proxy_hops)
    allowed, retry_after = limiter.check(client_ip)
    if not allowed:
        return templates.TemplateResponse(
            request,
            "setup.html",
            base_template_context(
                request,
                gsettings,
                lang=lang,
                error=translate("errors.too_many_attempts_retry", lang=lang, seconds=retry_after),
            ),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
        )

    cleaned_user = username.strip()
    err: str | None = None
    if len(cleaned_user) < 2 or len(cleaned_user) > 120 or any(ord(c) < 32 for c in cleaned_user):
        err = translate("errors.invalid_username_length", lang=lang)
    elif password != password_confirm:
        err = translate("errors.passwords_mismatch", lang=lang)
    else:
        err = validate_new_password(password, lang=lang)

    if err is not None:
        limiter.record_failure(client_ip)
        return templates.TemplateResponse(
            request,
            "setup.html",
            base_template_context(
                request,
                gsettings,
                lang=lang,
                error=err,
                entered_username=cleaned_user,
            ),
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    password_hash = await asyncio.to_thread(hash_password, password)
    setup_lock: asyncio.Lock = getattr(request.app.state, "setup_lock", _FALLBACK_SETUP_LOCK)
    async with setup_lock:
        if env_auth_configured(cfg) or await has_db_users(db):
            return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
        user = WebUser(
            username=cleaned_user,
            password_hash=password_hash,
            is_active=True,
            token_version=1,
            last_login_at=datetime.now(UTC),
        )
        db.add(user)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)

        detected = parse_accept_language(request.headers.get("accept-language"))
        if detected is not None:
            gsettings = await ensure_global_settings(db, cfg)
            gsettings.language = detected
            await db.commit()
            invalidate_global_settings_cache(request, gsettings)

    limiter.reset(client_ip)
    token, _ = sec.issue_session_token(
        subject=user.username,
        token_version=user.token_version,
        ttl_s=cfg.web_session_ttl_s,
    )
    resp = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    _set_session_cookie(resp, token, request, cfg)
    resp.delete_cookie(CSRF_COOKIE_NAME, path="/")
    logger.info("web_setup_completed", client_ip=client_ip)
    return resp


@router.get("/login", response_class=HTMLResponse)
async def login_page(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    sec: SecurityDep,
) -> Response:
    """Render Web UI login form."""
    if not cfg.web_auth_enabled:
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    if not env_auth_configured(cfg) and not await has_db_users(db):
        return RedirectResponse("/setup", status_code=status.HTTP_303_SEE_OTHER)

    next_path = safe_next_path(request.query_params.get("next"))
    if await _resolve_session_claims(request, db, cfg, sec) is not None:
        return RedirectResponse(next_path, status_code=status.HTTP_303_SEE_OTHER)

    scope, is_new = _ensure_csrf_scope(request)
    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings, use_accept_language=True)
    resp = templates.TemplateResponse(
        request,
        "login.html",
        base_template_context(
            request,
            gsettings,
            lang=lang,
            next_path=next_path,
            env_mode=env_auth_configured(cfg),
            message=request.query_params.get("message"),
            error=request.query_params.get("error"),
        ),
    )
    if is_new:
        _set_csrf_cookie(resp, scope, request, cfg)
    return resp


@router.post("/login", dependencies=[Depends(require_csrf)])
async def login_submit(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    sec: SecurityDep,
    limiter: LoginLimiterDep,
    username: str = Form(...),
    password: str = Form(...),
    next_path: str = Form("/"),
) -> Response:
    """Authenticate administrator against env credentials or WebUser DB record."""
    if not cfg.web_auth_enabled:
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)

    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings, use_accept_language=True)
    target_next = safe_next_path(next_path)
    client_ip = extract_client_ip(request, trusted_proxy_hops=cfg.trusted_proxy_hops)
    allowed, retry_after = limiter.check(client_ip)
    if not allowed:
        return templates.TemplateResponse(
            request,
            "login.html",
            base_template_context(
                request,
                gsettings,
                lang=lang,
                next_path=target_next,
                env_mode=env_auth_configured(cfg),
                error=translate("errors.too_many_failed_attempts", lang=lang, seconds=retry_after),
            ),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
        )

    cleaned_user = username.strip()
    authenticated_sub: str | None = None
    token_version = 1

    if env_auth_configured(cfg):
        env_user = cfg.web_auth_username.strip()
        user_ok = hmac.compare_digest(cleaned_user.encode("utf-8"), env_user.encode("utf-8"))
        if cfg.web_auth_password_hash.strip():
            pw_ok = await asyncio.to_thread(
                verify_password, password, cfg.web_auth_password_hash.strip()
            )
        else:
            pw_ok = hmac.compare_digest(
                password.encode("utf-8"), cfg.web_auth_password.encode("utf-8")
            )
        if user_ok and pw_ok:
            authenticated_sub = env_user
    else:
        user = (
            await db.execute(select(WebUser).where(WebUser.username == cleaned_user))
        ).scalar_one_or_none()
        if user is not None and user.is_active:
            if await asyncio.to_thread(verify_password, password, user.password_hash):
                authenticated_sub = user.username
                token_version = user.token_version
                user.last_login_at = datetime.now(UTC)
                await db.commit()
        else:
            await asyncio.to_thread(verify_password, password, _DUMMY_HASH)

    if authenticated_sub is None:
        limiter.record_failure(client_ip)
        logger.warning("web_login_failed", client_ip=client_ip)
        return templates.TemplateResponse(
            request,
            "login.html",
            base_template_context(
                request,
                gsettings,
                lang=lang,
                next_path=target_next,
                env_mode=env_auth_configured(cfg),
                error=translate("errors.invalid_credentials", lang=lang),
            ),
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    limiter.reset(client_ip)
    token, _ = sec.issue_session_token(
        subject=authenticated_sub,
        token_version=token_version,
        ttl_s=cfg.web_session_ttl_s,
    )
    resp = RedirectResponse(target_next, status_code=status.HTTP_303_SEE_OTHER)
    _set_session_cookie(resp, token, request, cfg)
    resp.delete_cookie(CSRF_COOKIE_NAME, path="/")
    logger.info("web_login_succeeded", client_ip=client_ip)
    return resp


@router.post("/logout", dependencies=[Depends(require_web_auth), Depends(require_csrf)])
async def logout_submit(
    request: Request,
    db: DbDep,
    cfg: ConfigDep,
    sec: SecurityDep,
) -> RedirectResponse:
    """Revoke current session token (JTI and DB token_version) and clear session cookies."""
    claims = getattr(request.state, "session_claims", None)
    if claims is not None:
        sec.revoke_jti(claims.jti, claims.expires_at)

    current_user = getattr(request.state, "current_user", None)
    if current_user and not env_auth_configured(cfg):
        user = (
            await db.execute(select(WebUser).where(WebUser.username == current_user))
        ).scalar_one_or_none()
        if user is not None:
            user.token_version += 1
            await db.commit()

    gsettings = await get_cached_global_settings(request, db, cfg)
    lang = resolve_request_language(request, gsettings)
    msg = quote(translate("auth.logged_out", lang=lang))
    resp = RedirectResponse(f"/login?message={msg}", status_code=status.HTTP_303_SEE_OTHER)
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return resp
