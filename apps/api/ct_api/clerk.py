"""Clerk session tokens. Implemented in M2."""

from __future__ import annotations

from fastapi import HTTPException


def resolve_clerk_principal(db, token: str):
    raise HTTPException(status_code=401, detail="session auth is not configured")
