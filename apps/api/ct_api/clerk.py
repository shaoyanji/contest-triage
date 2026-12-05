"""Clerk session tokens -> org principal.

Clerk session JWTs are RS256, signed by the instance's JWKS
(``{issuer}/.well-known/jwks.json``), and carry ``iss``, ``sub`` (user id),
``sid``, ``azp`` (the origin that minted it), ``exp``/``nbf``/``iat`` and, when
an organization is active, either the v2 ``o: {id, rol, slg}`` claim or the
v1 ``org_id``/``org_role``/``org_slug`` claims.

Every failure path is a 401. There is no unverified decode anywhere here.

TODO: set CLERK_SECRET_KEY and CLERK_PUBLISHABLE_KEY (and CLERK_ISSUER).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import system
from .models import Membership, Org, User
from .settings import Settings, get_settings

LEEWAY_SECONDS = 5


@dataclass(frozen=True)
class ClerkClaims:
    user_id: str
    session_id: str
    org_id: str | None
    org_role: str | None
    org_slug: str | None


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=600, timeout=5)


def signing_key(token: str, settings: Settings):
    url = settings.clerk_jwks_url or settings.clerk_issuer.rstrip("/") + "/.well-known/jwks.json"
    return _jwks_client(url).get_signing_key_from_jwt(token).key


def verify_session_token(token: str, settings: Settings | None = None) -> ClerkClaims:
    settings = settings or get_settings()
    if not settings.clerk_issuer:
        raise _unauthorized("session auth is not configured")
    try:
        key = signing_key(token, settings)
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=settings.clerk_issuer.rstrip("/"),
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "sub"], "verify_aud": False},
        )
    except Exception as exc:  # any verification or JWKS failure
        raise _unauthorized("invalid session token") from exc

    parties = [p.strip() for p in settings.clerk_authorized_parties.split(",") if p.strip()]
    azp = claims.get("azp")
    if parties and azp not in parties:
        raise _unauthorized("invalid session token")
    if claims.get("sts") not in (None, "active"):
        raise _unauthorized("session is not active")

    org = claims.get("o") if isinstance(claims.get("o"), dict) else {}
    return ClerkClaims(
        user_id=str(claims["sub"]),
        session_id=str(claims.get("sid") or ""),
        org_id=org.get("id") or claims.get("org_id"),
        org_role=org.get("rol") or claims.get("org_role"),
        org_slug=org.get("slg") or claims.get("org_slug"),
    )


def _slug(base: str, db: Session) -> str:
    base = re.sub(r"[^a-z0-9-]+", "-", base.lower()).strip("-")[:60] or "org"
    slug = base
    while db.scalar(select(Org.id).where(Org.slug == slug)) is not None:
        slug = f"{base}-{uuid.uuid4().hex[:6]}"
    return slug


def resolve_org(db: Session, claims: ClerkClaims) -> tuple[Org, User]:
    """Find or provision the org and user for verified claims.

    A Clerk organization maps to one org. A user with no active organization
    gets a personal org keyed ``user:{sub}``, so the free tier works without
    creating a Clerk organization first.
    """
    key = claims.org_id or f"user:{claims.user_id}"
    org = system.org_by_clerk_id(db, key)
    if org is None:
        name = claims.org_slug or ("Personal" if not claims.org_id else claims.org_id)
        org = Org(name=name, slug=_slug(claims.org_slug or claims.user_id, db), clerk_org_id=key)
        db.add(org)
        db.flush()
    role = "admin" if (claims.org_role or "").endswith("admin") or not claims.org_id else "member"
    user = db.scalar(select(User).where(User.org_id == org.id, User.clerk_user_id == claims.user_id))
    if user is None:
        user = User(org_id=org.id, clerk_user_id=claims.user_id, role=role)
        db.add(user)
        db.flush()
        db.add(Membership(org_id=org.id, user_id=user.id, role=role))
    elif user.role != role:
        user.role = role
    db.commit()
    return org, user


def resolve_clerk_principal(db: Session, token: str):
    from .auth import Principal

    claims = verify_session_token(token)
    org, user = resolve_org(db, claims)
    return Principal(org_id=org.id, via="clerk", user_id=user.id)
