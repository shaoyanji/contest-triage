"""Configuration, read from the environment. See .env.example."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "development"
    database_url: str = "postgresql+psycopg://ct:ct@localhost:5432/ct"
    redis_url: str = "redis://localhost:6379/0"
    public_api_url: str = "http://localhost:8000"
    public_web_url: str = "http://localhost:3000"
    cors_origins: str = "http://localhost:3000"

    # Scan limits. Checked before cloning where the provider exposes them.
    scan_timeout_seconds: int = 600
    clone_timeout_seconds: int = 120
    max_repo_size_mb: int = 250
    max_repo_files: int = 20_000
    max_upload_mb: int = 50
    max_scan_files_in_scope: int = 5_000
    scan_memory_limit_mb: int = 2048
    # Parent for per-scan temp dirs; empty means the system temp dir.
    scratch_dir: str = ""

    # Optional token for unauthenticated public-repo prechecks (rate limits).
    github_token: str = ""

    # GitHub App (M2).
    github_app_id: str = ""
    github_app_slug: str = ""
    github_app_private_key: str = ""
    github_webhook_secret: str = ""
    # OAuth credentials of the same App, used to prove the installing user can
    # see the installation before an org may claim it.
    github_app_client_id: str = ""
    github_app_client_secret: str = ""
    github_web_url: str = "https://github.com"
    github_api_url: str = "https://api.github.com"

    # Clerk (M2). The issuer is the Clerk Frontend API URL.
    clerk_secret_key: str = ""
    clerk_publishable_key: str = ""
    clerk_issuer: str = ""
    clerk_jwks_url: str = ""
    clerk_authorized_parties: str = ""

    # Signs short-lived state tokens (GitHub install flow).
    app_secret: str = "dev-insecure-change-me"

    # Stripe (M4).
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_pro: str = ""
    stripe_price_team: str = ""
    stripe_price_llm_metered: str = ""
    stripe_meter_event_name: str = "llm_invariants"

    # LLM pass model id; empty means the engine's deterministic heuristic.
    llm_model: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
