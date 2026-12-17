"""Session signing, password hashing, CSRF, rate limiting, and input validation helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from fastapi import Request

from zeekrmate.i18n import DEFAULT_LANGUAGE, translate

if TYPE_CHECKING:
    from zeekrmate.config import AppConfig

SESSION_COOKIE_NAME = "zeekrmate_session"
CSRF_COOKIE_NAME = "zeekrmate_csrf"

_TOKEN_ISSUER = "zeekrmate"
_TOKEN_AUDIENCE = "zeekrmate-web"
_SESSION_SALT = b"zeekrmate-web-session-v1-salt"
_CSRF_SALT = b"zeekrmate-web-csrf-v1-salt"

_PBKDF2_ITERATIONS = 600_000
_MIN_PASSWORD_CHARS = 10
_MAX_PASSWORD_BYTES = 1024
_MAX_TOKEN_LENGTH = 4096

_COMMON_PASSWORDS = frozenset(
    {
        "1234567890",
        "123456789012",
        "admin12345",
        "administrator",
        "changeme123",
        "password123",
        "password1234",
        "qwerty12345",
        "zeekrmate123",
    }
)


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


def derive_subkey(encryption_key: str, salt: bytes) -> bytes:
    """Derive a domain-separated 32-byte key from ENCRYPTION_KEY."""
    if not encryption_key:
        raise ValueError("ENCRYPTION_KEY must not be empty")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=100_000,
    )
    return kdf.derive(encryption_key.encode("utf-8"))


def validate_new_password(password: str, *, lang: str = DEFAULT_LANGUAGE) -> str | None:
    """Validate password length and common-password rules; return error message or None."""
    if len(password) < _MIN_PASSWORD_CHARS:
        return translate(
            "errors.password_too_short",
            lang=lang,
            min_chars=_MIN_PASSWORD_CHARS,
        )
    if len(password.encode("utf-8")) > _MAX_PASSWORD_BYTES:
        return translate(
            "errors.password_too_long",
            lang=lang,
            max_bytes=_MAX_PASSWORD_BYTES,
        )
    if password.strip().lower() in _COMMON_PASSWORDS:
        return translate("errors.password_too_common", lang=lang)
    return None


def hash_password(password: str, *, iterations: int = _PBKDF2_ITERATIONS) -> str:
    """Hash a password with per-user random salt using PBKDF2-HMAC-SHA256."""
    pw_bytes = password.encode("utf-8")
    if len(pw_bytes) > _MAX_PASSWORD_BYTES:
        raise ValueError("Password exceeds maximum allowed byte length")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw_bytes, salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64u_encode(salt)}${_b64u_encode(digest)}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify plaintext password against stored PBKDF2-SHA256 hash in constant time."""
    if not password or not stored_hash:
        return False
    pw_bytes = password.encode("utf-8")
    if len(pw_bytes) > _MAX_PASSWORD_BYTES:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        if iterations < 100_000:
            return False
        salt = _b64u_decode(parts[2])
        expected = _b64u_decode(parts[3])
    except Exception:
        return False
    derived = hashlib.pbkdf2_hmac("sha256", pw_bytes, salt, iterations)
    return hmac.compare_digest(derived, expected)


@dataclass(frozen=True)
class SessionClaims:
    """Verified session claims extracted from an HS256 ZeekrMate cookie."""

    subject: str
    token_version: int
    jti: str
    issued_at: int
    expires_at: int


class WebSecurityManager:
    """Issues and verifies session tokens and session-bound CSRF tokens."""

    def __init__(self, encryption_key: str, *, max_revoked_jtis: int = 10_000) -> None:
        self._session_key = derive_subkey(encryption_key, _SESSION_SALT)
        self._csrf_key = derive_subkey(encryption_key, _CSRF_SALT)
        self._max_revoked_jtis = max(1, int(max_revoked_jtis))
        self._revoked_jtis: dict[str, int] = {}

    def revoke_jti(self, jti: str, expires_at: int, *, now: int | None = None) -> None:
        """Record a revoked session JTI until its natural expiration timestamp."""
        if not jti:
            return
        current_ts = int(time.time()) if now is None else int(now)
        if expires_at <= current_ts:
            self._revoked_jtis.pop(jti, None)
            return
        if len(self._revoked_jtis) >= self._max_revoked_jtis and jti not in self._revoked_jtis:
            for k, exp in list(self._revoked_jtis.items()):
                if exp <= current_ts:
                    self._revoked_jtis.pop(k, None)
            while len(self._revoked_jtis) >= self._max_revoked_jtis:
                oldest_jti = next(iter(self._revoked_jtis))
                self._revoked_jtis.pop(oldest_jti, None)
        self._revoked_jtis[jti] = int(expires_at)

    def issue_session_token(
        self,
        *,
        subject: str,
        token_version: int,
        ttl_s: int,
        now: int | None = None,
    ) -> tuple[str, SessionClaims]:
        """Issue a fixed-HS256 signed session token and return (token, claims)."""
        iat = int(time.time()) if now is None else int(now)
        exp = iat + max(60, int(ttl_s))
        jti = secrets.token_urlsafe(16)
        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "iss": _TOKEN_ISSUER,
            "aud": _TOKEN_AUDIENCE,
            "sub": subject,
            "ver": int(token_version),
            "iat": iat,
            "exp": exp,
            "jti": jti,
        }
        h_b64 = _b64u_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode())
        p_b64 = _b64u_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        sig = hmac.new(self._session_key, signing_input, hashlib.sha256).digest()
        token = f"{h_b64}.{p_b64}.{_b64u_encode(sig)}"
        return token, SessionClaims(
            subject=subject,
            token_version=int(token_version),
            jti=jti,
            issued_at=iat,
            expires_at=exp,
        )

    def verify_session_token(
        self,
        token: str | None,
        *,
        now: int | None = None,
    ) -> SessionClaims | None:
        """Verify HS256 signature and required claims; return None on any invalid token."""
        if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_LENGTH:
            return None
        parts = token.split(".")
        if len(parts) != 3:
            return None
        h_b64, p_b64, sig_b64 = parts
        try:
            signing_input = f"{h_b64}.{p_b64}".encode("ascii")
            provided_sig = _b64u_decode(sig_b64)
        except Exception:
            return None

        expected_sig = hmac.new(self._session_key, signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(provided_sig, expected_sig):
            return None

        try:
            header = json.loads(_b64u_decode(h_b64).decode("utf-8"))
            payload = json.loads(_b64u_decode(p_b64).decode("utf-8"))
        except Exception:
            return None

        if not isinstance(header, dict) or header.get("alg") != "HS256":
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("iss") != _TOKEN_ISSUER or payload.get("aud") != _TOKEN_AUDIENCE:
            return None

        sub = payload.get("sub")
        ver = payload.get("ver")
        iat = payload.get("iat")
        exp = payload.get("exp")
        jti = payload.get("jti")
        if (
            not isinstance(sub, str)
            or not sub
            or not isinstance(ver, int)
            or isinstance(ver, bool)
            or not isinstance(iat, int)
            or isinstance(iat, bool)
            or not isinstance(exp, int)
            or isinstance(exp, bool)
            or not isinstance(jti, str)
            or not jti
            or exp <= iat
        ):
            return None

        current_ts = int(time.time()) if now is None else int(now)
        if current_ts >= exp:
            return None

        revoked_exp = self._revoked_jtis.get(jti)
        if revoked_exp is not None:
            if current_ts < revoked_exp:
                return None
            self._revoked_jtis.pop(jti, None)

        return SessionClaims(
            subject=sub,
            token_version=ver,
            jti=jti,
            issued_at=iat,
            expires_at=exp,
        )

    def issue_csrf_token(self, scope_id: str, *, ttl_s: int = 86400) -> str:
        """Issue an HMAC-signed CSRF token bound to scope_id (session jti or anon nonce)."""
        exp = int(time.time()) + max(300, int(ttl_s))
        msg = f"{scope_id}:{exp}".encode()
        mac = hmac.new(self._csrf_key, msg, hashlib.sha256).digest()
        return f"{exp}.{_b64u_encode(mac)}"

    def verify_csrf_token(self, token: str | None, scope_id: str) -> bool:
        """Verify CSRF token matches scope_id and has not expired."""
        if not isinstance(token, str) or not token or "." not in token or len(token) > 512:
            return False
        exp_str, sig_b64 = token.split(".", 1)
        try:
            exp = int(exp_str)
            provided_mac = _b64u_decode(sig_b64)
        except Exception:
            return False
        if int(time.time()) >= exp:
            return False
        msg = f"{scope_id}:{exp}".encode()
        expected_mac = hmac.new(self._csrf_key, msg, hashlib.sha256).digest()
        return hmac.compare_digest(provided_mac, expected_mac)


class LoginRateLimiter:
    """In-memory per-IP sliding-window rate limiter with accurate Retry-After."""

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_s: int = 300,
        max_keys: int = 10_000,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_s = max(1, int(window_s))
        self.max_keys = max(1, int(max_keys))
        self._failures: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._failures.setdefault(key, deque())
        cutoff = now - self.window_s
        while q and q[0] <= cutoff:
            q.popleft()
        if not q:
            self._failures.pop(key, None)
            return deque()
        return q

    def _evict_if_needed(self, now: float) -> None:
        if len(self._failures) < self.max_keys:
            return
        cutoff = now - self.window_s
        for k in list(self._failures.keys()):
            q = self._failures[k]
            while q and q[0] <= cutoff:
                q.popleft()
            if not q:
                self._failures.pop(k, None)
        while len(self._failures) >= self.max_keys:
            oldest_key = next(iter(self._failures))
            self._failures.pop(oldest_key, None)

    def check(self, key: str, *, now: float | None = None) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        ts = time.monotonic() if now is None else now
        q = self._prune(key, ts)
        if len(q) >= self.max_attempts:
            retry_after = max(1, int((q[0] + self.window_s) - ts) + 1)
            return False, retry_after
        return True, 0

    def record_failure(self, key: str, *, now: float | None = None) -> None:
        """Record a failed login attempt for key."""
        ts = time.monotonic() if now is None else now
        if key not in self._failures:
            self._evict_if_needed(ts)
        q = self._prune(key, ts)
        q.append(ts)
        self._failures[key] = q

    def reset(self, key: str) -> None:
        """Clear recorded failures for key on successful login."""
        self._failures.pop(key, None)


def _normalize_ip(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip()
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1 : candidate.index("]")]
    elif candidate.count(":") == 1 and "." in candidate:
        candidate = candidate.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def extract_client_ip(request: Request, *, trusted_proxy_hops: int = 0) -> str:
    """Extract normalized IPv4/IPv6 client IP respecting trusted_proxy_hops."""
    direct_ip = _normalize_ip(request.client.host if request.client else None) or "unknown"
    if trusted_proxy_hops <= 0:
        return direct_ip
    xff = request.headers.get("x-forwarded-for", "")
    if not xff:
        return direct_ip
    chain = [ip for part in xff.split(",") if (ip := _normalize_ip(part)) is not None]
    if not chain:
        return direct_ip
    # With N trusted proxy hops in front, pick the client IP before those hops.
    idx = max(0, len(chain) - trusted_proxy_hops)
    return chain[idx]


def parse_bearer_token(header: str | None) -> str | None:
    """Parse an Authorization: Bearer <token> header within safe length bounds."""
    if not isinstance(header, str) or len(header) > 8192:
        return None
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token if token else None


def validate_http_url(raw: str | None, *, lang: str = DEFAULT_LANGUAGE) -> str | None:
    """Validate optional URL uses http/https and has a non-empty host."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > 255:
        raise ValueError(translate("errors.url_too_long", lang=lang))
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(translate("errors.url_invalid_scheme", lang=lang))
    return cleaned


def parse_finite_decimal(
    raw: Any,
    *,
    field_name: str,
    allow_none: bool = True,
    min_value: Decimal | None = None,
    max_value: Decimal | None = None,
    lang: str = DEFAULT_LANGUAGE,
) -> Decimal | None:
    """Parse a finite Decimal within optional inclusive bounds."""
    if raw is None:
        if allow_none:
            return None
        raise ValueError(translate("errors.decimal_required", lang=lang, field=field_name))
    text = str(raw).strip()
    if not text:
        if allow_none:
            return None
        raise ValueError(translate("errors.decimal_required", lang=lang, field=field_name))
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(translate("errors.decimal_invalid", lang=lang, field=field_name)) from exc
    if not value.is_finite():
        raise ValueError(translate("errors.decimal_not_finite", lang=lang, field=field_name))
    if min_value is not None and value < min_value:
        raise ValueError(
            translate(
                "errors.decimal_below_min",
                lang=lang,
                field=field_name,
                min_value=min_value,
            )
        )
    if max_value is not None and value > max_value:
        raise ValueError(
            translate(
                "errors.decimal_above_max",
                lang=lang,
                field=field_name,
                max_value=max_value,
            )
        )
    return value


_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SENSITIVE_KV_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|access_token|refresh_token|"
    r"api_key|apikey|authorization|hmac_secret_key|prod_secret|vin_key|vin_iv)"
    r"""(["']?\s*[:=]\s*["']?)([^\s"',;}\]\r\n&]+)"""
)


def redact_sensitive_text(raw: Any, *, max_len: int = 300) -> str:
    """Scrub bearer tokens and sensitive key/value pairs from error text and truncate."""
    text = str(raw or "").strip()
    if not text:
        return ""
    scrubbed = _BEARER_RE.sub("Bearer [REDACTED]", text)
    scrubbed = _SENSITIVE_KV_RE.sub(r"\1\2[REDACTED]", scrubbed)
    if max_len > 0 and len(scrubbed) > max_len:
        return scrubbed[:max_len]
    return scrubbed


def is_request_https(request: Request, cfg: AppConfig) -> bool:
    """Determine if the client-facing connection is HTTPS (direct, base_url, or trusted proxy)."""
    if request.url.scheme.lower() == "https":
        return True
    if cfg.base_url.strip().lower().startswith("https://"):
        return True
    cached_gs = getattr(getattr(request, "app", None), "state", None)
    gs = getattr(cached_gs, "global_settings_cache", None) if cached_gs is not None else None
    if (
        gs is not None
        and getattr(gs, "base_url", None)
        and str(gs.base_url).strip().lower().startswith("https://")
    ):
        return True
    if cfg.trusted_proxy_hops > 0:
        xfp = request.headers.get("x-forwarded-proto", "")
        if xfp:
            protos = [part.strip().lower() for part in xfp.split(",") if part.strip()]
            if protos:
                idx = max(0, len(protos) - cfg.trusted_proxy_hops)
                if protos[idx] == "https":
                    return True
    return False


def safe_next_path(raw: str | None) -> str:
    """Allow only relative single-slash paths without control characters."""
    if not isinstance(raw, str):
        return "/"
    cleaned = raw.strip()
    if (
        not cleaned
        or any(ord(c) < 32 or ord(c) == 127 for c in cleaned)
        or "\\" in cleaned
        or not cleaned.startswith("/")
        or cleaned.startswith("//")
    ):
        return "/"
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme
        or parsed.netloc
        or not parsed.path.startswith("/")
        or parsed.path.startswith("//")
    ):
        return "/"
    return cleaned
