"""Settings from the environment, plan definitions."""

from __future__ import annotations

import os
import tempfile
from typing import Any

from dotenv import load_dotenv

MIB = 1024**2
GIB = 1024**3
_REQUIRED = ("SECRET_KEY", "MASTER_KEY", "DATABASE_URL")


def _bool(value: str | None, default: bool) -> bool:
    return default if value in (None, "") else value.strip().lower() in {"1", "true", "yes", "on"}


def load_settings(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read settings from the environment (``.env`` is loaded first); ``overrides`` win."""
    load_dotenv()
    env = os.environ.get

    def num(name: str, default: int) -> int:
        return int(env(name) or default)

    settings: dict[str, Any] = {
        "SECRET_KEY": env("SECRET_KEY"),
        "MASTER_KEY": env("MASTER_KEY"),
        "MASTER_KEY_VERSION": num("MASTER_KEY_VERSION", 1),
        "MASTER_KEY_PREVIOUS": env("MASTER_KEY_PREVIOUS", ""),
        "DATABASE_URL": env("DATABASE_URL"),
        "AUTO_CREATE_TABLES": False,
        "BRAND_NAME": env("BRAND_NAME", "CloudVault"),
        # Public address of the web app: used in e-mails and links, and as the only allowed Origin.
        "PUBLIC_URL": (env("PUBLIC_URL") or env("RENDER_EXTERNAL_URL") or "http://localhost:8000").rstrip("/"),
        "EXTRA_ORIGINS": [o.strip().rstrip("/") for o in (env("EXTRA_ORIGINS") or "").split(",") if o.strip()],
        "COOKIE_SECURE": _bool(env("COOKIE_SECURE"), False),
        "TRUSTED_PROXIES": num("TRUSTED_PROXIES", 0),
        # --- object storage ---
        "MINIO_ENDPOINT": env("MINIO_ENDPOINT", "localhost:9000"),
        "MINIO_ACCESS_KEY": env("MINIO_ACCESS_KEY", ""),
        "MINIO_SECRET_KEY": env("MINIO_SECRET_KEY", ""),
        "MINIO_BUCKET": env("MINIO_BUCKET", "storage-chunks"),
        "MINIO_REGION": env("MINIO_REGION", ""),
        "MINIO_SECURE": _bool(env("MINIO_SECURE"), False),
        # --- uploads and chunking ---
        "MAX_UPLOAD_BYTES": num("MAX_UPLOAD_BYTES", GIB),
        "UPLOAD_PART_BYTES": num("UPLOAD_PART_BYTES", 4 * MIB),
        "UPLOAD_TEMP_DIR": env("UPLOAD_TEMP_DIR") or os.path.join(tempfile.gettempdir(), "cloudvault"),
        "CHUNK_MIN_SIZE": num("CHUNK_MIN_SIZE", 256 * 1024),
        "CHUNK_MAX_SIZE": num("CHUNK_MAX_SIZE", 10 * MIB),
        "CHUNK_BOUNDARY_BITS": num("CHUNK_BOUNDARY_BITS", 20),
        "TRASH_DAYS": num("TRASH_DAYS", 30),
        "MAX_VERSIONS": num("MAX_VERSIONS", 20),
        # --- plans ---
        "QUOTA_FREE": num("QUOTA_FREE", 2 * GIB),
        "QUOTA_PRO": num("QUOTA_PRO", 100 * GIB),
        "QUOTA_BUSINESS": num("QUOTA_BUSINESS", 1024 * GIB),
        "PRICE_PRO": num("PRICE_PRO", 19900),  # paise per 30 days
        "PRICE_BUSINESS": num("PRICE_BUSINESS", 79900),
        # --- accounts ---
        "ALLOW_REGISTRATION": _bool(env("ALLOW_REGISTRATION"), True),
        "REQUIRE_EMAIL_VERIFICATION": _bool(env("REQUIRE_EMAIL_VERIFICATION"), False),
        "REQUIRE_ADMIN_MFA": _bool(env("REQUIRE_ADMIN_MFA"), False),
        "ADMIN_EMAIL": (env("ADMIN_EMAIL") or "").strip().lower(),
        "ADMIN_PASSWORD": env("ADMIN_PASSWORD", ""),
        # --- e-mail: brevo (HTTP API), smtp, or none ---
        "MAIL_PROVIDER": env("MAIL_PROVIDER", "none"),
        "MAIL_FROM": env("MAIL_FROM", ""),
        "BREVO_API_KEY": env("BREVO_API_KEY", ""),
        "SMTP_HOST": env("SMTP_HOST", ""),
        "SMTP_PORT": num("SMTP_PORT", 587),
        "SMTP_USER": env("SMTP_USER", ""),
        "SMTP_PASSWORD": env("SMTP_PASSWORD", ""),
        "SMTP_TLS": _bool(env("SMTP_TLS"), True),
        # --- optional AI provider (any OpenAI-compatible chat endpoint: Groq, Gemini, Ollama...) ---
        "AI_BASE_URL": (env("AI_BASE_URL") or "").rstrip("/"),
        "AI_API_KEY": env("AI_API_KEY", ""),
        "AI_MODEL": env("AI_MODEL", ""),
        "AI_NAME": env("AI_NAME", ""),
        # --- optional malware scanner and payments ---
        "CLAMAV_HOST": env("CLAMAV_HOST", ""),
        "CLAMAV_PORT": num("CLAMAV_PORT", 3310),
        "RAZORPAY_KEY_ID": env("RAZORPAY_KEY_ID", ""),
        "RAZORPAY_KEY_SECRET": env("RAZORPAY_KEY_SECRET", ""),
        "RAZORPAY_WEBHOOK_SECRET": env("RAZORPAY_WEBHOOK_SECRET", ""),
        # --- media analysis limits ---
        "MEDIA_MAX_PIXELS": num("MEDIA_MAX_PIXELS", 50_000_000),
        "MEDIA_MAX_BYTES": num("MEDIA_MAX_BYTES", 512 * MIB),
        "VIDEO_MAX_SECONDS": num("VIDEO_MAX_SECONDS", 3 * 3600),
        "VIDEO_FRAMES": num("VIDEO_FRAMES", 64),
        "SCAN_INTERVAL_HOURS": num("SCAN_INTERVAL_HOURS", 24),
        # --- process ---
        "RUN_WORKER": _bool(env("RUN_WORKER"), True),
        "RATE_LIMITS": _bool(env("RATE_LIMITS"), True),
        "SENTRY_DSN": env("SENTRY_DSN", ""),
        "WEB_DIST": env("WEB_DIST") or os.path.join(os.path.dirname(os.path.dirname(__file__)), "web", "dist"),
    }
    settings.update(overrides or {})
    missing = [name for name in _REQUIRED if not settings.get(name)]
    if missing:
        raise RuntimeError(f"Missing required settings: {', '.join(missing)}. Copy .env.example to .env and fill it in.")
    return settings


def plans(config) -> dict[str, dict]:
    return {
        "free": {"name": "Free", "quota": config["QUOTA_FREE"], "price": 0, "teams": 1, "links": 25},
        "pro": {"name": "Pro", "quota": config["QUOTA_PRO"], "price": config["PRICE_PRO"], "teams": 5, "links": 500},
        "business": {"name": "Business", "quota": config["QUOTA_BUSINESS"], "price": config["PRICE_BUSINESS"],
                     "teams": 50, "links": 5000},
    }
