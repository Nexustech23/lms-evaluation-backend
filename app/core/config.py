from pydantic import model_validator, Field
from typing import Literal
from pydantic_settings import BaseSettings, SettingsConfigDict

# Secrets that must never sign real tokens. The default value below is
# deliberately in this set, so a production deploy that forgets to set
# JWT_SECRET_KEY fails fast at startup instead of silently accepting
# forgeable tokens (anyone could mint a role=1 / superadmin token).
_WEAK_JWT_SECRETS = {
    "", "change-me-in-production", "changeme", "change_me", "secret",
    "your-secret-key", "dev", "test", "jwt-secret",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    MONGODB_URI: str = "mongodb://localhost:27017"
    DB_NAME: str = "lms_evaluation"

    JWT_SECRET_KEY: str = "change-me-in-production"
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_DAYS: int = 1
    JWT_COOKIE_NAME: str = "access_token_cookie"

    ENV: str = "development"
    CORS_ORIGINS: str = "http://localhost:3000"

    # Public address of the web app, used only for the link in the Reports digest email (e.g. https://app.example.com).
    # Empty = the digest says "Open Reports in the app" without a link.
    REPORTS_APP_URL: str = ""

    # Outgoing email for the Reports weekly digest, over plain SMTP (works with Amazon SES, ZeptoMail, Brevo, Zoho or any SMTP
    # relay). All empty = nothing can be sent; the digest then records "not configured". Put the password only in the server's .env.
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""
    SMTP_STARTTLS: bool = True

    # Login domain for auto-generated institute-student accounts. Not a real
    # deliverable mailbox — it's only ever used as the student's login id.
    STUDENT_EMAIL_DOMAIN: str = "students.local"

    # Single source of truth for USD->INR display on the AI-usage/activity-log cost
    # columns (app.utils.ai_pricing.to_inr) — update this one value to refresh the
    # rate everywhere it's shown, rather than duplicating it per frontend component.
    # An internal display estimate, not a live/billing-grade FX rate.
    USD_TO_INR_RATE: float = 88.0

    GEMINI_API_KEY: str = ""
    # Model that reads a question paper into text (one call per upload). Change it in .env to try
    # another Gemini model; it must have a price in app/utils/ai_pricing.py to be costed.
    GEMINI_PAPER_MODEL: str = "gemini-3.1-flash-lite"
    # Image detail Gemini uses when reading scanned pages. "high" uses roughly 4x the tokens per
    # page of the default and read small handwriting and maths symbols better in testing.
    GEMINI_OCR_MEDIA_RESOLUTION: Literal["default", "low", "medium", "high"] = "high"
    # Question-paper extraction. 0 = send the PDF as is (the original behaviour). A value above 0
    # renders each page to an image at that dpi (typed papers are vector, so more dpi = more detail)
    # and sends the images at high resolution. Off until verified against real papers.
    PAPER_EXTRACT_RENDER_DPI: int = 0
    # Question-paper generation: plan every question first, then write the questions in parallel batches (much faster
    # for a big paper). Off by default: the paper is written in one call, as before. Papers below the marks threshold
    # always use one call, and any failure of the plan falls back to one call.
    PAPER_PLAN_FIRST: bool = False
    PAPER_PLAN_MIN_MARKS: int = 40
    PAPER_PLAN_BATCH_SIZE: int = 5
    PAPER_PLAN_MAX_PARALLEL: int = 6
    # The answer check: a second Claude call that re-solves every question and flags answers that differ from the key.
    # Switched off for now (saves about 11 s and 2 rupees a paper, but nothing warns about a wrong answer). When off, the
    # faculty's "check answers" box is ignored and the paper reports the check as skipped. Set true to bring it back.
    PAPER_ANSWER_CHECK: bool = False
    # How hard the model thinks while it writes the paper (cost and time follow the thinking). "default" sends no
    # effort, which is the old behaviour (the model's own default, high on Sonnet 5.5).
    PAPER_WRITER_EFFORT: Literal["default", "low", "medium", "high"] = "medium"
    IMAGEKIT_PUBLIC_KEY: str = ""
    IMAGEKIT_PRIVATE_KEY: str = ""
    IMAGEKIT_URL_ENDPOINT: str = ""

    ANTHROPIC_API_KEY: str = ""
    REDIS_URL: str = "redis://localhost:6379"

    QDRANT_URL: str = "http://localhost:6333"
    QDRANT_API_KEY: str = ""

    # Roadmap "Learning Resources" feature (app/services/rag/search_clients.py).
    # Optional — search_youtube() degrades to [] when unset.
    YOUTUBE_API_KEY: str = ""

    # Rate limiting (see app/core/rate_limit.py). All windows are 60s.
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_GLOBAL_PER_MINUTE: int = 200          # per IP, applied to every request
    RATE_LIMIT_AI_PER_MINUTE: int = 10               # per user, on single-action AI endpoints
    RATE_LIMIT_BULK_GRADING_PER_MINUTE: int = 60      # per user, /evaluate-answer-script only —
    # its "Evaluate All" button fires one request per ungraded answer script at once
    RATE_LIMIT_AUTH_PER_MINUTE: int = 10              # per IP, on public unauthenticated endpoints
    RATE_LIMIT_BULK_UPDATE_PER_MINUTE: int = 10       # per user, on bulk-update uploads
    RATE_LIMIT_REPORTS_BY_VIEW_PER_MINUTE: int = 30   # per user, on the OBE By View reports (heavy reads)

    # Bulk update of existing records from a file (app/services/bulk_update.py).
    BULK_UPDATE_MAX_ROWS: int = 2000                  # rows in one file
    BULK_UPDATE_PREVIEW_HOURS: int = 24               # a preview can be applied for this long
    BULK_UPDATE_UNDO_DAYS: int = 7                    # an applied update can be undone for this long

    # Set true ONLY when the app sits behind a trusted reverse proxy / load
    # balancer that sets X-Forwarded-For. When false, rate-limit keys use the
    # direct socket peer (correct for direct exposure; behind a proxy it
    # would lump every client under the proxy's IP). Never enable this on a
    # directly-internet-facing deployment — clients could spoof the header.
    TRUST_PROXY_HEADERS: bool = False

    # SSRF guard (see app/utils/net.py). Comma-separated extra hostnames the
    # server is allowed to fetch from, on top of the ImageKit host (always
    # allowed) — e.g. a CDN used for question-paper uploads. Leave empty to
    # rely on the public-IP-only check alone.
    OUTBOUND_FETCH_ALLOWED_HOSTS: str = ""

    @property
    def is_production(self) -> bool:
        return self.ENV.lower() == "production"

    @property
    def outbound_fetch_allowed_hosts_list(self) -> list[str]:
        hosts = [h.strip().lower() for h in self.OUTBOUND_FETCH_ALLOWED_HOSTS.split(",") if h.strip()]
        endpoint = self.IMAGEKIT_URL_ENDPOINT.strip()
        if endpoint:
            from urllib.parse import urlparse

            host = urlparse(endpoint if "://" in endpoint else f"https://{endpoint}").hostname
            if host:
                hosts.append(host.lower())
        return hosts

    @model_validator(mode="after")
    def _reject_weak_jwt_secret_in_production(self) -> "Settings":
        if self.is_production and (
            self.JWT_SECRET_KEY.strip().lower() in _WEAK_JWT_SECRETS
            or len(self.JWT_SECRET_KEY) < 32
        ):
            raise ValueError(
                "JWT_SECRET_KEY must be a strong random value (>= 32 chars) when ENV=production. "
                'Generate one with:  python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        return self

    @model_validator(mode="after")
    def _reject_wildcard_cors_with_credentials(self) -> "Settings":
        # app/main.py mounts CORSMiddleware with allow_credentials=True. The
        # CORS spec forbids "*" with credentials, and Starlette would silently
        # reflect the Origin instead — turning it into an any-origin
        # credentialed policy. Fail fast instead.
        if "*" in self.cors_origins_list:
            raise ValueError(
                'CORS_ORIGINS must be an explicit list of origins — "*" is not allowed '
                "because the API sends credentials (cookies)."
            )
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    # Observability (see app/core/observability.py). PERF_LOG logs one line
    # per request (method path status duration_ms); SLOW_QUERY_MS logs any
    # MongoDB command slower than this. Both are cheap; turn PERF_LOG off in
    # steady-state prod if the log volume is unwanted.
    PERF_LOG_ENABLED: bool = True
    PERF_LOG_SLOW_MS: int = 500          # requests slower than this log at WARNING
    SLOW_QUERY_MS: int = 100             # slow threshold; detailed mode also records fast commands
    # Testing diagnostics: JSON console + per-process files, no automatic rotation.
    # Empty LOG_FILE disables disk output. Never enable raw body/provider dumps.
    LOG_LEVEL: str = "INFO"
    DETAILED_LOGGING: bool = True
    LOG_FILE: str = "logs/application-{hostname}-{pid}.jsonl"
    RESOURCE_LOG_INTERVAL_SECONDS: float = Field(default=30.0, ge=5, le=3600, allow_inf_nan=False)
    DEPENDENCY_LOG_INTERVAL_SECONDS: float = Field(default=30.0, ge=5, le=3600, allow_inf_nan=False)
    DEPENDENCY_PROBE_TIMEOUT_SECONDS: float = Field(default=2.0, ge=0.1, le=10, allow_inf_nan=False)
    JOB_HEARTBEAT_SECONDS: float = Field(default=30.0, ge=5, le=300, allow_inf_nan=False)
    JOB_STALL_WARNING_SECONDS: float = Field(default=300.0, ge=30, le=86400, allow_inf_nan=False)

    # Concurrency (Phase 1). THREAD_POOL_WORKERS sizes the executor used by
    # asyncio.to_thread for the blocking SDK calls (Gemini/Claude/Playwright/
    # requests) — per worker process. MONGO_MAX_POOL_SIZE caps Motor's
    # connection pool per worker. gunicorn worker count is set in the
    # Dockerfile via WEB_CONCURRENCY, not here.
    THREAD_POOL_WORKERS: int = 24
    MONGO_MAX_POOL_SIZE: int = 50
    # Staged rollout: enable only after the deferred report fact equivalence checks.
    REPORT_COURSE_FACTS_ENABLED: bool = False
    REPORT_VIEWS_ENABLED: bool = False
    REPORT_EXPORTS_ENABLED: bool = False
    REPORT_EMAIL_DELIVERY_ENABLED: bool = False
    # Report builds one report worker runs at the same time. For more capacity run more worker
    # processes (docker compose --profile reports up -d --scale lms-report-worker=N); claims are atomic.
    REPORT_WORKER_MAX_JOBS: int = Field(default=4, ge=1, le=16)
    # Report jobs are durable in Mongo in both modes. Mongo mode runs the
    # dedicated polling worker without requiring a Redis transport.
    REPORT_QUEUE_TRANSPORT: Literal["redis", "mongo"] = "mongo"

    # Task queue (Phase 2 — see app/core/queue.py + app/worker.py). The AI /
    # PDF / transcript jobs can run in a separate `worker` container or
    # in-process.
    #   "inline" (default) — run the job in the web process as a background
    #              task; the request responds immediately and the job runs
    #              after. No worker container needed, so a plain
    #              `docker compose up` works out of the box. Same model as
    #              the pre-Phase-2 FastAPI BackgroundTasks (a restart mid-job
    #              loses that job — no retry).
    #   "inline_sync" — inline but awaited before responding. Test suite only.
    #   "redis"  — enqueue to arq; a running `lms-worker` container executes
    #              the job off the request path. Set QUEUE_MODE=redis in .env
    #              and `docker compose --profile queue up -d` when you want
    #              jobs off the web tier / horizontally scalable.
    QUEUE_MODE: Literal["inline", "inline_sync", "redis"] = "inline"
    ARQ_MAX_JOBS: int = 12               # concurrent jobs per worker process
    ARQ_JOB_TIMEOUT_SECONDS: int = 1800   # hard cap per job (grading + transcript can be slow)


settings = Settings()
