"""
Zebu (MYNT) OAuth HTTP client and configuration.

Only calls the endpoints documented at https://api.zebuetrade.com/OAuth/.
What Zebu documents, and what is still unconfirmed, is recorded in ZEBU_BROKER.md.
Nothing here logs or raises provider text, tokens, codes or secrets.
"""

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode, urlsplit

import httpx

from config.settings import settings
from services.broker_safety import validate_api_call

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://go.mynt.in/OAuthlogin/authorize/oauth"
API_BASE = "https://go.mynt.in/NorenWClientAPI"
CALLBACK_PATH = "/api/broker/zebu/callback"

_HTTP_TIMEOUT = 10.0
_CALL_DEADLINE = 15.0
_MAX_LIFETIME_SECONDS = 366 * 24 * 3600


class ZebuOAuthError(Exception):
    """Base class. `code` is safe to show to the browser."""

    code = "failed"


class ZebuNotAvailable(ZebuOAuthError):
    code = "unavailable"


class ZebuInvalidGrant(ZebuOAuthError):
    """The code or refresh token was refused. A fresh sign-in is needed."""

    code = "rejected"


class ZebuTemporaryError(ZebuOAuthError):
    """Network trouble, rate limit or provider outage. Safe to try again later."""

    code = "temporarily_unavailable"


class ZebuContractError(ZebuOAuthError):
    """Zebu answered with something the documented contract does not allow."""

    code = "unexpected_response"


class ZebuIdentityUnavailable(ZebuOAuthError):
    """Zebu did not tell us which broker account was authorised."""

    code = "identity_unverified"


@dataclass(frozen=True)
class ZebuConfig:
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str

    @property
    def secure_cookie(self) -> bool:
        return self.redirect_uri.startswith("https://")


@dataclass(frozen=True)
class ZebuTokens:
    access_token: str = field(repr=False)
    refresh_token: Optional[str] = field(repr=False, default=None)
    expires_at: Optional[datetime] = None
    uid: Optional[str] = None
    actid: Optional[str] = None


@dataclass(frozen=True)
class ZebuIdentity:
    uid: str
    actid: str


# ── Configuration ───────────────────────────────────────────────────


def config_problems() -> list[str]:
    """Why Zebu is switched off. Names settings only, never their values."""
    if not settings.ZEBU_OAUTH_ENABLED:
        return ["ZEBU_OAUTH_ENABLED is false"]
    problems = [
        f"{name} is not set"
        for name in ("ZEBU_OAUTH_CLIENT_ID", "ZEBU_OAUTH_CLIENT_SECRET", "ZEBU_OAUTH_REDIRECT_URI")
        if not getattr(settings, name).strip()
    ]
    uri = settings.ZEBU_OAUTH_REDIRECT_URI.strip()
    if uri:
        parts = urlsplit(uri)
        local = parts.hostname in ("localhost", "127.0.0.1")
        if parts.scheme != "https" and not (parts.scheme == "http" and local):
            problems.append("ZEBU_OAUTH_REDIRECT_URI must use https")
        if parts.path != CALLBACK_PATH or parts.query or parts.fragment or parts.username:
            problems.append(f"ZEBU_OAUTH_REDIRECT_URI must be an exact URL ending in {CALLBACK_PATH}")
    if not settings.ZEBU_OAUTH_STATE_CONFIRMED:
        # Without a returned state, a code cannot be tied to the attempt that asked for it.
        problems.append("ZEBU_OAUTH_STATE_CONFIRMED is false (MYNT must return the state parameter)")
    return problems


def get_config() -> ZebuConfig:
    if config_problems():
        raise ZebuNotAvailable("Zebu OAuth is not available")
    return ZebuConfig(
        client_id=settings.ZEBU_OAUTH_CLIENT_ID.strip(),
        client_secret=settings.ZEBU_OAUTH_CLIENT_SECRET.strip(),
        redirect_uri=settings.ZEBU_OAUTH_REDIRECT_URI.strip(),
    )


def is_available() -> bool:
    return not config_problems()


def authorize_url(config: ZebuConfig, state: str) -> str:
    return f"{AUTHORIZE_URL}?{urlencode({'client_id': config.client_id, 'state': state})}"


# ── HTTP ────────────────────────────────────────────────────────────


def http_client() -> httpx.AsyncClient:
    """One place to build the client, so tests can swap in a mock transport."""
    return httpx.AsyncClient(timeout=_HTTP_TIMEOUT, follow_redirects=False)


def encode_jdata(payload: dict) -> str:
    return "jData=" + json.dumps(payload)


async def _post(route: str, payload: dict, bearer: str = "") -> dict:
    url = f"{API_BASE}{route}"
    validate_api_call(url, "POST")
    headers = {"Content-Type": "text/plain"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"

    async def send() -> httpx.Response:
        async with http_client() as client:
            return await client.post(url, content=encode_jdata(payload), headers=headers)

    try:
        response = await asyncio.wait_for(send(), _CALL_DEADLINE)
    except (httpx.HTTPError, asyncio.TimeoutError) as e:
        logger.warning("Zebu %s failed: %s", route, type(e).__name__)
        raise ZebuTemporaryError(f"{route} unreachable") from None

    if response.status_code == 429 or response.status_code >= 500:
        logger.warning("Zebu %s returned HTTP %s", route, response.status_code)
        raise ZebuTemporaryError(f"{route} HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        logger.warning("Zebu %s returned an unreadable body (HTTP %s)", route, response.status_code)
        raise ZebuContractError(f"{route} unreadable")
    if response.status_code != 200 and data.get("stat") == "Ok":
        raise ZebuContractError(f"{route} HTTP {response.status_code}")
    return data


def _is_invalid_grant(data: dict) -> bool:
    message = str(data.get("emsg") or "").lower()
    return any(word in message for word in ("invalid", "expired", "revoked"))


def _parse_expiry(raw) -> Optional[datetime]:
    """`expires_in` is documented as a string of seconds. None means Zebu did not say."""
    if raw is None or raw == "":
        return None
    try:
        seconds = int(str(raw).strip())
    except ValueError:
        raise ZebuContractError("expires_in is not a number") from None
    if not 0 < seconds <= _MAX_LIFETIME_SECONDS:
        raise ZebuContractError("expires_in is out of range")
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def _text(value) -> Optional[str]:
    return value.strip() or None if isinstance(value, str) else None


def _parse_tokens(data: dict) -> ZebuTokens:
    access_token = _text(data.get("access_token"))
    if not access_token:
        raise ZebuContractError("no access token")
    return ZebuTokens(
        access_token=access_token,
        refresh_token=_text(data.get("refresh_token")),
        expires_at=_parse_expiry(data.get("expires_in")),
        uid=_text(data.get("uid")),
        actid=_text(data.get("actid")),
    )


async def exchange_code(config: ZebuConfig, code: str) -> ZebuTokens:
    """Trade the authorization code for tokens. Never retried: the code is single use."""
    checksum = hashlib.sha256(
        f"{config.client_id}{config.client_secret}{code}".encode()
    ).hexdigest()
    data = await _post("/GenAcsTok", {"code": code, "checksum": checksum})
    if data.get("stat") != "Ok":
        raise ZebuInvalidGrant("code refused")
    return _parse_tokens(data)


async def refresh_tokens(refresh_token: str) -> ZebuTokens:
    data = await _post("/RefreshToken", {"refresh_token": refresh_token})
    if data.get("stat") != "Ok":
        if _is_invalid_grant(data):
            raise ZebuInvalidGrant("refresh token refused")
        raise ZebuTemporaryError("refresh failed")
    return _parse_tokens(data)


async def resolve_identity(tokens: ZebuTokens) -> ZebuIdentity:
    """
    Ask Zebu which account the token belongs to.

    ClientDetails needs a `uid` in the request, and only Zebu's own token response may
    supply it. The documented sample does not include one, so without it we stop here.
    """
    if not tokens.uid:
        raise ZebuIdentityUnavailable("token response has no uid")
    requested = tokens.actid or tokens.uid
    data = await _post(
        "/ClientDetails",
        {"uid": tokens.uid, "actid": requested, "brkname": "ZEBU"},
        bearer=tokens.access_token,
    )
    actid = _text(data.get("actid"))
    if data.get("stat") != "Ok" or not actid or actid.upper() != requested.upper():
        raise ZebuIdentityUnavailable("account could not be verified")
    return ZebuIdentity(uid=tokens.uid, actid=actid)


async def logout(access_token: str, uid: str) -> bool:
    """Ask Zebu to invalidate the token. Best effort."""
    try:
        data = await _post("/Logout", {"uid": uid}, bearer=access_token)
    except ZebuOAuthError:
        return False
    return data.get("stat") == "Ok"


def mask_account(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    return "•" * max(3, len(value) - 3) + value[-3:] if len(value) > 4 else "•" * len(value)
