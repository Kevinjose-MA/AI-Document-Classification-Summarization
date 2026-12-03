"""
CORS configuration.

CORS_ORIGINS: comma-separated list of exact frontend origins
              (scheme://host[:port], no path, no trailing slash).
              Default: http://localhost:5173 (Vite dev server).

Production example (set in the hosting platform's environment, not in code):
    CORS_ORIGINS=https://your-frontend.vercel.app

Wildcards are refused. Credentials are disabled because the frontend authenticates
with an Authorization: Bearer header, not cookies.
"""
import logging
import os
from urllib.parse import urlsplit

logger = logging.getLogger("CORS")

DEFAULT_ORIGINS = "http://localhost:5173"


def parse_cors_origins(raw: str | None) -> list[str]:
    origins = []
    for item in (raw if raw is not None else DEFAULT_ORIGINS).split(","):
        o = item.strip().rstrip("/")
        if not o:
            continue
        if "*" in o:
            logger.warning("Ignoring wildcard CORS origin %r; list exact origins instead.", o)
            continue
        parts = urlsplit(o)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.path or parts.query:
            logger.warning("Ignoring malformed CORS origin %r (expected scheme://host[:port]).", o)
            continue
        origins.append(f"{parts.scheme}://{parts.netloc}".lower())
    return origins


def cors_settings() -> dict:
    return {
        "allow_origins": parse_cors_origins(os.getenv("CORS_ORIGINS")),
        "allow_credentials": False,
        "allow_methods": ["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        "allow_headers": ["Authorization", "Content-Type"],
        "max_age": 600,
    }
