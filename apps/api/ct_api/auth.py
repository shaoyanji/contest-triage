"""Request authentication. Every request resolves to exactly one org.

Two credentials are accepted:

* ``Authorization: Bearer ct_live_...`` — an API key, for the CLI and CI
* a Clerk session JWT, as a bearer token or the ``__session`` cookie, for the
  web app

Verification fails closed: any error resolving a credential is a 401, never a
fallback to some default org.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from . import system
from .dal import API_KEY_PREFIX
from .db import get_db


@dataclass(frozen=True)
class Principal:
    org_id: uuid.UUID
    via: str  # "api_key" | "clerk"
    user_id: uuid.UUID | None = None
    api_key_id: uuid.UUID | None = None


def _unauthorized(detail: str = "authentication required") -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header[:7].lower() == "bearer ":
        return header[7:].strip() or None
    return None


def require_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    token = _bearer(request)
    if token and token.startswith(API_KEY_PREFIX):
        key = system.resolve_api_key(db, token)
        if key is None:
            raise _unauthorized("invalid API key")
        db.commit()
        return Principal(org_id=key.org_id, via="api_key", api_key_id=key.id)

    session_token = token or request.cookies.get("__session")
    if session_token:
        from .clerk import resolve_clerk_principal

        return resolve_clerk_principal(db, session_token)

    raise _unauthorized()
