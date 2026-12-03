"""Direct Google OIDC for the invited, same-origin staging site."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Callable, Mapping
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import requests

GOOGLE_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
STATE_COOKIE = "vtn_oidc_state"
DEFAULT_NEXT = "/voices-of-the-north-app.html#me"
MAX_NEXT_LENGTH = 512
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
STAGING_ENVS = frozenset({"staging", "production", "prod"})


class OIDCError(Exception):
    """A safe, user-facing OIDC failure.

    ``code`` is a stable machine-readable code suitable for a redirect fragment;
    it never contains token contents, secrets or provider error bodies.
    """

    def __init__(self, status: int, code: str, description: str = ""):
        super().__init__(code)
        self.status = status
        self.code = code
        self.description = description


@dataclass(frozen=True)
class Settings:
    enabled: bool
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = ""
    invites: frozenset[str] = frozenset()
    admins: frozenset[str] = frozenset()
    secret: str = ""
    state_ttl: int = 600
    session_ttl: int = 8 * 60 * 60
    timeout: float = 10.0
    authorize_url: str = GOOGLE_AUTHORIZE_URL
    token_url: str = GOOGLE_TOKEN_URL

    @property
    def secure_cookie(self) -> bool:
        return self.redirect_uri.startswith("https://")

    @property
    def session_cookie(self) -> str:
        return "__Host-vtn_session" if self.secure_cookie else "vtn_session"

    def is_invited(self, email: str) -> bool:
        return normalize_email(email) in self.invites

    def role_for(self, email: str) -> str:
        return "admin" if normalize_email(email) in self.admins else "member"


@dataclass(frozen=True)
class Identity:
    email: str
    name: str
    role: str
    subject: str

    @property
    def owner_id(self) -> str:
        # Keep one record namespace when the same invited Google account changes
        # email, without storing or exposing the Google subject as the owner ID.
        return "google:" + hashlib.sha256(self.subject.encode("utf-8")).hexdigest()


def normalize_email(value: object) -> str:
    return str(value or "").strip().lower()


def _csv_set(value: str) -> frozenset[str]:
    return frozenset(
        normalize_email(item) for item in value.split(",") if normalize_email(item)
    )


def _valid_redirect_uri(value: str) -> bool:
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    if (
        not parts.hostname or parts.username is not None or parts.query or parts.fragment
        or parts.path != "/api/auth/oidc/callback"
    ):
        return False
    return parts.scheme == "https" or (
        parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")
    )


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    return Settings(
        enabled=str(env.get("VTN_OIDC_ENABLED", "0")).strip() == "1",
        client_id=str(env.get("VTN_OIDC_CLIENT_ID", "")).strip(),
        client_secret=str(env.get("VTN_OIDC_CLIENT_SECRET", "")).strip(),
        redirect_uri=str(env.get("VTN_OIDC_REDIRECT_URI", "")).strip(),
        invites=_csv_set(str(env.get("VTN_INVITE_EMAILS", ""))),
        admins=_csv_set(str(env.get("VTN_ADMIN_EMAILS", ""))),
        secret=str(env.get("VTN_SECRET", "")).strip(),
    )


def config_problems(
    settings: Settings,
    env_name: str = "local",
    *,
    demo_auth: bool | None = None,
    demo_allow_admin: bool | None = None,
    database_required: bool | None = None,
    database_url: str | None = None,
    records_dir: str | None = None,
    allowed_origins: str | None = None,
    records_token: str | None = None,
) -> list[str]:
    """Return explicit configuration problems; an empty list means usable.

    ``env_name=staging`` applies the fail-closed staging gates required by
    RELEASE-ACCEPTANCE D02/A02.  Local development keeps ``VTN_DEMO_AUTH``
    available so existing suites and the offline demo continue to work.
    """
    staging = str(env_name or "local").strip().lower() in STAGING_ENVS
    problems: list[str] = []
    if not settings.enabled:
        if staging:
            problems.append("VTN_OIDC_ENABLED must be 1 in staging")
    else:
        if not settings.client_id:
            problems.append("VTN_OIDC_CLIENT_ID is required")
        if not settings.client_secret:
            problems.append("VTN_OIDC_CLIENT_SECRET is required for the web client")
        if not _valid_redirect_uri(settings.redirect_uri):
            problems.append(
                "VTN_OIDC_REDIRECT_URI must be the exact https callback (http is localhost-only)"
            )
        if len(settings.secret) < 32:
            problems.append("VTN_SECRET must be a stable random value of at least 32 characters")
        if staging and not settings.invites:
            problems.append("VTN_INVITE_EMAILS must contain the private invite allowlist")
        if staging and (not settings.admins or not settings.admins.issubset(settings.invites)):
            problems.append("VTN_ADMIN_EMAILS must name invited reviewers")
    if staging:
        if demo_auth is None:
            demo_auth = os.environ.get("VTN_DEMO_AUTH", "1") == "1"
        if demo_allow_admin is None:
            demo_allow_admin = os.environ.get("VTN_DEMO_ALLOW_ADMIN", "1") == "1"
        if demo_auth:
            problems.append("VTN_DEMO_AUTH must be 0 in staging")
        if demo_allow_admin:
            problems.append("VTN_DEMO_ALLOW_ADMIN must be 0 in staging")
        if database_required is None:
            database_required = os.environ.get("VTN_DATABASE_REQUIRED", "0") == "1"
        if not database_required:
            problems.append("VTN_DATABASE_REQUIRED must be 1 in staging")
        if database_url is None:
            database_url = os.environ.get("DATABASE_URL", "")
        if not str(database_url or "").strip():
            problems.append("DATABASE_URL must be set when VTN_DATABASE_REQUIRED=1")
        if records_dir is None:
            records_dir = os.environ.get("VTN_RECORDS_DIR", "")
        if not str(records_dir or "").strip():
            problems.append("VTN_RECORDS_DIR must point at the mounted private-audio disk")
        if allowed_origins is None:
            allowed_origins = os.environ.get("VTN_ALLOWED_ORIGINS", "")
        redirect = urlsplit(settings.redirect_uri) if _valid_redirect_uri(settings.redirect_uri) else None
        origins = {value.strip().rstrip("/") for value in str(allowed_origins or "").split(",") if value.strip()}
        if not redirect or redirect.scheme != "https" or origins != {f"https://{redirect.netloc}"}:
            problems.append("VTN_ALLOWED_ORIGINS must match the HTTPS callback origin in staging")
        if records_token is None:
            records_token = os.environ.get("VTN_RECORDS_TOKEN", "")
        if str(records_token or "").strip():
            problems.append("VTN_RECORDS_TOKEN must be unset in staging (legacy shared token)")
    return problems


def require_config(settings: Settings, env_name: str = "local", **kwargs) -> None:
    problems = config_problems(settings, env_name, **kwargs)
    if problems:
        raise RuntimeError("OIDC/staging configuration is not safe to start: " + "; ".join(problems))


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, body: str) -> str:
    return hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()


def sign_payload(secret: str, payload: dict) -> str:
    body = _b64u(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    return body + "." + _sign(secret, body)


def verify_payload(secret: str, token: str, now: int | None = None) -> dict:
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.[0-9a-f]{64}", token):
        raise OIDCError(400, "OIDC_BAD_STATE")
    body, signature = token.split(".", 1)
    if not hmac.compare_digest(signature, _sign(secret, body)):
        raise OIDCError(400, "OIDC_BAD_STATE")
    try:
        payload = json.loads(_unb64u(body))
    except Exception:
        raise OIDCError(400, "OIDC_BAD_STATE") from None
    if not isinstance(payload, dict):
        raise OIDCError(400, "OIDC_BAD_STATE")
    expiry = payload.get("exp")
    if not isinstance(expiry, int) or expiry <= int(time.time() if now is None else now):
        raise OIDCError(400, "OIDC_EXPIRED")
    return payload


def safe_next(value: object) -> str:
    """Return a same-origin relative path, or the default account route."""
    raw = str(value or "").strip()
    if not raw or len(raw) > MAX_NEXT_LENGTH or "\r" in raw or "\n" in raw:
        return DEFAULT_NEXT
    if not raw.startswith("/") or raw.startswith("//") or raw.startswith("/\\"):
        return DEFAULT_NEXT
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc:
        return DEFAULT_NEXT
    path = parts.path or "/"
    return urlunsplit(("", "", path, parts.query, parts.fragment))


def _fragment_target(next_path: str, key: str, value: str) -> str:
    """Append ``key=value`` to the hash fragment without dropping the route."""
    parts = urlsplit(safe_next(next_path))
    fragment = parts.fragment or "me"
    item = f"{key}={quote(value, safe='')}"
    separator = "&" if "?" in fragment else "?"
    fragment = f"{fragment}{separator}{item}"
    return urlunsplit(("", "", parts.path or "/", parts.query, fragment))


def make_state_cookie(settings: Settings, next_path: str, now: int | None = None) -> tuple[str, int]:
    stamp = int(time.time() if now is None else now)
    payload = {
        "typ": "state",
        "state": secrets.token_urlsafe(32),
        "nonce": secrets.token_urlsafe(32),
        "verifier": secrets.token_urlsafe(48),
        "next": safe_next(next_path),
        "exp": stamp + settings.state_ttl,
    }
    return sign_payload(settings.secret, payload), settings.state_ttl


def begin_login(settings: Settings, next_path: str = DEFAULT_NEXT) -> tuple[str, str, int]:
    """Return ``(authorize_url, state_cookie_value, max_age)``."""
    if not settings.enabled:
        raise OIDCError(404, "OIDC_DISABLED")
    cookie, max_age = make_state_cookie(settings, next_path)
    state_payload = verify_payload(settings.secret, cookie)
    challenge = _b64u(hashlib.sha256(state_payload["verifier"].encode("ascii")).digest())
    params = {
        "client_id": settings.client_id,
        "redirect_uri": settings.redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state_payload["state"],
        "nonce": state_payload["nonce"],
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "online",
        "prompt": "select_account",
    }
    return settings.authorize_url + "?" + urlencode(params), cookie, max_age


def exchange_code(settings: Settings, code: str, verifier: str) -> dict:
    """Exchange an authorization code at Google's token endpoint."""
    try:
        response = requests.post(
            settings.token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": settings.client_id,
                "client_secret": settings.client_secret,
                "redirect_uri": settings.redirect_uri,
                "code_verifier": verifier,
            },
            timeout=(3, settings.timeout),
            allow_redirects=False,
        )
    except requests.RequestException:
        raise OIDCError(502, "OIDC_TOKEN_UNAVAILABLE") from None
    if response.status_code != 200:
        raise OIDCError(502, "OIDC_TOKEN_EXCHANGE_FAILED")
    try:
        payload = response.json()
    except ValueError:
        raise OIDCError(502, "OIDC_TOKEN_EXCHANGE_FAILED") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("id_token"), str):
        raise OIDCError(502, "OIDC_TOKEN_EXCHANGE_FAILED")
    return payload


def verify_id_token(settings: Settings, token: str) -> dict:
    """Verify Google's ID token signature and standard claims."""
    try:
        from google.auth.transport.requests import Request as GoogleRequest
        from google.oauth2 import id_token as google_id_token

        claims = google_id_token.verify_oauth2_token(
            token, GoogleRequest(), audience=settings.client_id
        )
    except Exception:
        raise OIDCError(401, "OIDC_INVALID_ID_TOKEN") from None
    if not isinstance(claims, dict):
        raise OIDCError(401, "OIDC_INVALID_ID_TOKEN")
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise OIDCError(401, "OIDC_INVALID_ID_TOKEN")
    if str(claims.get("aud") or "") != settings.client_id:
        raise OIDCError(401, "OIDC_INVALID_ID_TOKEN")
    return claims


def _claims_identity(settings: Settings, claims: dict, expected_nonce: str) -> Identity:
    if claims.get("email_verified") is not True:
        raise OIDCError(403, "OIDC_EMAIL_NOT_VERIFIED")
    if not hmac.compare_digest(
        str(claims.get("nonce") or "").encode("utf-8"), expected_nonce.encode("utf-8")
    ):
        raise OIDCError(403, "OIDC_NONCE_MISMATCH")
    email = normalize_email(claims.get("email"))
    if not EMAIL_RE.match(email):
        raise OIDCError(403, "OIDC_EMAIL_MISSING")
    if not settings.is_invited(email):
        raise OIDCError(403, "OIDC_NOT_INVITED")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject or len(subject) > 255:
        raise OIDCError(401, "OIDC_INVALID_ID_TOKEN")
    name = str(claims.get("name") or email.split("@")[0]).strip()[:120]
    return Identity(email=email, name=name, role=settings.role_for(email), subject=subject)


def complete_login(
    settings: Settings,
    *,
    code: str,
    state: str,
    cookie_value: str,
    provider_error: str = "",
    exchanger: Callable[[Settings, str, str], dict] | None = None,
    verifier: Callable[[Settings, str], dict] | None = None,
) -> tuple[Identity, str]:
    """Complete the callback and return ``(identity, next_path)``.

    ``exchanger``/``verifier`` are injectable for local tests; production uses
    Google's token endpoint and signature verification.
    """
    if not settings.enabled:
        raise OIDCError(404, "OIDC_DISABLED")
    if provider_error:
        raise OIDCError(401, "OIDC_PROVIDER_ERROR")
    if not code or not state:
        raise OIDCError(400, "OIDC_MISSING_CODE")
    try:
        payload = verify_payload(settings.secret, cookie_value)
    except OIDCError:
        raise
    if payload.get("typ") != "state":
        raise OIDCError(400, "OIDC_BAD_STATE")
    if not hmac.compare_digest(
        str(payload.get("state") or "").encode("utf-8"), str(state).encode("utf-8")
    ):
        raise OIDCError(400, "OIDC_BAD_STATE")
    token_payload = (exchanger or exchange_code)(settings, code, str(payload.get("verifier") or ""))
    token = token_payload.get("id_token") if isinstance(token_payload, dict) else None
    if not isinstance(token, str):
        raise OIDCError(502, "OIDC_TOKEN_EXCHANGE_FAILED")
    claims = (verifier or verify_id_token)(settings, token)
    identity = _claims_identity(settings, claims, str(payload.get("nonce") or ""))
    return identity, safe_next(payload.get("next"))


def make_session(settings: Settings, identity: Identity, now: int | None = None) -> str:
    stamp = int(time.time() if now is None else now)
    return sign_payload(
        settings.secret,
        {
            "typ": "session",
            "email": identity.email,
            "name": identity.name,
            "sub": identity.subject,
            "exp": stamp + settings.session_ttl,
        },
    )


def read_session(settings: Settings, cookie: str) -> tuple[Identity, int] | None:
    try:
        payload = verify_payload(settings.secret, cookie)
    except OIDCError:
        return None
    email = normalize_email(payload.get("email"))
    subject = payload.get("sub")
    if payload.get("typ") != "session" or not subject or not settings.is_invited(email):
        return None
    identity = Identity(email, str(payload.get("name") or ""), settings.role_for(email), str(subject))
    return identity, int(payload["exp"])


def error_target(next_path: str, error_code: str) -> str:
    return _fragment_target(next_path, "oidc_error", error_code)


def cookie_next(settings: Settings, cookie_value: str) -> str:
    """Best-effort post-login route from the signed state cookie."""
    try:
        payload = verify_payload(settings.secret, cookie_value)
    except OIDCError:
        return DEFAULT_NEXT
    return safe_next(payload.get("next"))


def status(settings: Settings) -> dict:
    """Public, secret-free discovery information for the sign-in button."""
    return {
        "enabled": bool(settings.enabled),
        "loginUrl": "/api/auth/oidc/login" if settings.enabled else "",
        "inviteRequired": bool(settings.invites),
    }
