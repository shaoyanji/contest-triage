"""GitHub App authentication.

Three credentials, from longest- to shortest-lived:

* the App private key (env, never leaves the process)
* an App JWT, RS256, signed with that key, valid for under 10 minutes; it can
  only call ``/app/...`` endpoints
* an installation access token, minted with the App JWT for one installation,
  read-only on ``contents`` and valid for one hour; this is what clones

TODO: register the App and set GITHUB_APP_ID / GITHUB_APP_PRIVATE_KEY /
GITHUB_WEBHOOK_SECRET.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
import jwt

from .settings import Settings, get_settings

# Clock skew allowance on iat, and total lifetime under GitHub's 10 minute cap.
JWT_BACKDATE_SECONDS = 60
JWT_LIFETIME_SECONDS = 540
# Re-mint a cached installation token once it is this close to expiry.
TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
INSTALLATION_PERMISSIONS = {"contents": "read", "metadata": "read"}


class GitHubAppError(RuntimeError):
    pass


class NotConfigured(GitHubAppError):
    pass


@dataclass(frozen=True)
class InstallationToken:
    token: str
    expires_at: datetime


def _private_key(settings: Settings) -> str:
    key = settings.github_app_private_key.replace("\\n", "\n").strip()
    if not settings.github_app_id or not key:
        raise NotConfigured("GitHub App is not configured (GITHUB_APP_ID / GITHUB_APP_PRIVATE_KEY)")
    return key


def app_jwt(settings: Settings | None = None, *, now: float | None = None) -> str:
    settings = settings or get_settings()
    now = int(now if now is not None else time.time())
    payload = {
        "iat": now - JWT_BACKDATE_SECONDS,
        "exp": now + JWT_LIFETIME_SECONDS,
        "iss": str(settings.github_app_id),
    }
    return jwt.encode(payload, _private_key(settings), algorithm="RS256")


def _client(settings: Settings, client: httpx.Client | None) -> httpx.Client:
    return client or httpx.Client(base_url=settings.github_api_url, timeout=15)


def _app_headers(settings: Settings) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {app_jwt(settings)}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _check(r: httpx.Response, what: str) -> dict:
    if r.status_code >= 400:
        raise GitHubAppError(f"{what} failed: HTTP {r.status_code}")
    return r.json()


_cache: dict[int, InstallationToken] = {}
_cache_lock = threading.Lock()


def installation_token(
    installation_id: int,
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
    use_cache: bool = True,
) -> InstallationToken:
    settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    if use_cache:
        with _cache_lock:
            hit = _cache.get(installation_id)
        if hit and hit.expires_at - now > TOKEN_REFRESH_MARGIN:
            return hit
    c = _client(settings, client)
    r = c.post(
        f"/app/installations/{installation_id}/access_tokens",
        headers=_app_headers(settings),
        json={"permissions": INSTALLATION_PERMISSIONS},
    )
    body = _check(r, "minting installation token")
    tok = InstallationToken(
        token=body["token"],
        expires_at=datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00")),
    )
    if use_cache:
        with _cache_lock:
            _cache[installation_id] = tok
    return tok


def get_installation(
    installation_id: int, *, settings: Settings | None = None, client: httpx.Client | None = None
) -> dict:
    settings = settings or get_settings()
    r = _client(settings, client).get(f"/app/installations/{installation_id}", headers=_app_headers(settings))
    return _check(r, "fetching installation")


def verify_webhook_signature(body: bytes, signature: str | None, secret: str) -> bool:
    """``X-Hub-Signature-256: sha256=<hex HMAC of the raw body>``. Fails closed."""
    if not secret or not signature or not signature.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature[len("sha256=") :])


# --- install-flow state --------------------------------------------------------
# The install callback is a browser redirect from github.com, so it carries no
# session. The org is bound into a short-lived HMAC-signed ``state`` instead.

STATE_TTL_SECONDS = 1800


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign_state(org_id: str, *, settings: Settings | None = None, now: float | None = None) -> str:
    settings = settings or get_settings()
    payload = _b64(json.dumps({"org": org_id, "exp": int((now or time.time()) + STATE_TTL_SECONDS)}).encode())
    mac = hmac.new(settings.app_secret.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{_b64(mac)}"


def verify_state(state: str, *, settings: Settings | None = None, now: float | None = None) -> str | None:
    settings = settings or get_settings()
    try:
        payload, mac = state.split(".", 1)
        expected = hmac.new(settings.app_secret.encode(), payload.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(mac)):
            return None
        data = json.loads(_unb64(payload))
        if int(data["exp"]) < (now or time.time()):
            return None
        return str(data["org"])
    except Exception:
        return None


def install_url(org_id: str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    if not settings.github_app_slug:
        raise NotConfigured("GitHub App is not configured (GITHUB_APP_SLUG)")
    return f"https://github.com/apps/{settings.github_app_slug}/installations/new?state={sign_state(org_id, settings=settings)}"
