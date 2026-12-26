import os

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Placeholder for local development. It's published in this repository, so
# anything signed with it can be forged by anyone.
INSECURE_DEFAULT = "change-me-in-production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://localhost/yaguar"
    jwt_secret: str = INSECURE_DEFAULT
    jwt_algorithm: str = "HS256"
    # 30 days — this is a phone-first app for shopkeepers; a 24h token meant
    # the session died every morning and taps "did nothing" (David's report,
    # 2026-07-17). Safe enough here: the cookie is httpOnly, and role/module
    # revocation doesn't depend on token expiry (membership is re-checked
    # from the DB on every request — see middleware/auth.py). Keep in sync
    # with TOKEN_MAX_AGE_SECONDS in the frontend's session.ts.
    jwt_expire_minutes: int = 60 * 24 * 30
    debug: bool = False

    # Comma-separated list of exact allowed origins, plus a regex for Vercel
    # preview deployments of the frontend (which get a unique URL per deploy).
    cors_allowed_origins: str = "http://localhost:3000"
    cors_allowed_origin_regex: str = r"https://yaguar-front[a-z0-9-]*\.vercel\.app"

    # AI agents. Swapping providers (e.g. to Gemini) is meant to be just
    # changing llm_provider/llm_model — no agent code should import a
    # provider SDK directly. See src/domains/agents/llm.py.
    llm_provider: str = "openai"
    llm_model: str = "gpt-4o-mini"
    openai_api_key: str = ""
    google_api_key: str = ""

    # Vercel automatically sends this as `Authorization: Bearer <value>`
    # on every cron invocation when a CRON_SECRET env var is set on the
    # project — the name is fixed by Vercel's convention, not ours.
    cron_secret: str = INSECURE_DEFAULT

    # Neon requires TLS. Only turned off to run against a local Postgres.
    database_ssl: bool = True

    @model_validator(mode="after")
    def _refuse_public_jwt_secret(self):
        """In production, starting with the published secret would let anyone
        sign a session for any user, so it's better not to start at all.
        VERCEL_ENV is set by Vercel; previews and local runs are unaffected."""
        if os.environ.get("VERCEL_ENV") == "production" and self.jwt_secret == INSECURE_DEFAULT:
            raise ValueError("Falta la variable de entorno JWT_SECRET en producción")
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]


settings = Settings()
