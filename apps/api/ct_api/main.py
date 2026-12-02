"""FastAPI application."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from contest_triage import __version__ as engine_version

from .routes import orgs, scans, suppressions
from .settings import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="contest-triage Cloud API",
        version="0.1.0",
        description="Scope-to-findings triage for competitive audits, as a service.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        return {"ok": True, "engine": engine_version}

    app.include_router(scans.router)
    app.include_router(suppressions.router)
    app.include_router(orgs.router)
    return app


app = create_app()
