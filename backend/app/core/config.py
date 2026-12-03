"""
Central backend configuration — the single source for database and secret settings.

Required environment variables (names unchanged from the existing Render setup):
    MONGO_URI                  mongodb:// or mongodb+srv:// connection string
    DB_NAME                    MongoDB database name
    SECRET_KEY                 JWT signing key, at least 32 bytes
    CREDENTIAL_ENCRYPTION_KEY  Fernet key (32 url-safe base64-encoded bytes), used by
                               app/core/encryption.py for stored IMAP passwords

Optional:
    GEMINI_API (or GEMINI_API_1..n)   LLM features degrade without it (warning logged)
    CLOUDINARY_*                      external blob storage; GridFS is used otherwise
    EMAIL_USER / EMAIL_PASS           legacy global mailbox

There are deliberately NO defaults for credentials: a missing or invalid value stops the
application at startup with a ConfigurationError naming the variable. Error and log
messages name variables only and never include their values.

For local development, values may come from backend/.env (python-dotenv). Set
DOTENV_DISABLE=1 to skip .env loading (used by tests to stay hermetic).
"""
import logging
import os
from dataclasses import dataclass
from typing import Mapping

from dotenv import load_dotenv
from mongoengine import connect

if os.getenv("DOTENV_DISABLE", "").strip().lower() not in ("1", "true", "yes"):
    load_dotenv()

logger = logging.getLogger("CONFIG")

MIN_SECRET_KEY_BYTES = 32
_MAX_DB_NAME_BYTES = 63
_DB_NAME_FORBIDDEN = set('/\\. "$*<>:|?\x00')
REQUIRED_VARIABLES = ("MONGO_URI", "DB_NAME", "SECRET_KEY", "CREDENTIAL_ENCRYPTION_KEY")


class ConfigurationError(RuntimeError):
    """Mandatory configuration is missing or invalid. Messages never contain values."""


@dataclass(frozen=True)
class Settings:
    mongo_uri: str
    db_name: str
    secret_key: str
    credential_encryption_key: str
    gemini_configured: bool

    def __repr__(self) -> str:  # keep secrets out of logs, tracebacks and debuggers
        return (f"Settings(db_name={self.db_name!r}, mongo_uri=<set>, secret_key=<set>, "
                f"credential_encryption_key=<set>, gemini_configured={self.gemini_configured})")

    __str__ = __repr__


def _fernet_key_is_valid(key: str) -> bool:
    """Validate exactly as app/core/encryption.py consumes the key: Fernet(key.encode())."""
    from cryptography.fernet import Fernet
    try:
        Fernet(key.encode())
        return True
    except (ValueError, TypeError):   # binascii.Error is a ValueError subclass
        return False


def load_settings(environ: Mapping[str, str]) -> Settings:
    """Validate configuration from a mapping (os.environ in production). Pure: no I/O."""
    problems = []

    def required(name: str):
        value = environ.get(name)
        if value is None or not value.strip():
            problems.append(f"{name} is not set")
            return None
        return value

    mongo_uri = required("MONGO_URI")
    db_name = required("DB_NAME")
    secret_key = required("SECRET_KEY")
    encryption_key = required("CREDENTIAL_ENCRYPTION_KEY")

    if mongo_uri is not None and not mongo_uri.strip().startswith(("mongodb://", "mongodb+srv://")):
        problems.append("MONGO_URI must start with mongodb:// or mongodb+srv://")

    if db_name is not None:
        name = db_name.strip()
        if len(name.encode("utf-8")) > _MAX_DB_NAME_BYTES or any(c in _DB_NAME_FORBIDDEN for c in name):
            problems.append("DB_NAME is not a valid MongoDB database name "
                            "(max 63 bytes; no spaces or any of / \\ . \" $ * < > : | ?)")

    # The key is used byte-for-byte as before (no stripping), so existing tokens stay valid.
    if secret_key is not None and len(secret_key.encode("utf-8")) < MIN_SECRET_KEY_BYTES:
        problems.append(f"SECRET_KEY must be at least {MIN_SECRET_KEY_BYTES} bytes long")

    if encryption_key is not None and not _fernet_key_is_valid(encryption_key):
        problems.append("CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key "
                        "(expected 32 url-safe base64-encoded bytes)")

    if problems:
        raise ConfigurationError(
            "Invalid backend configuration:\n  - " + "\n  - ".join(problems) +
            "\nSet these environment variables (Render: service → Environment). "
            "Values are never printed."
        )

    gemini_configured = any(
        (environ.get(k) or "").strip()
        for k in environ if k == "GEMINI_API" or k.startswith("GEMINI_API_")
    )
    if not gemini_configured:
        logger.warning("GEMINI_API is not set: summaries, LLM routing fallback and chat will not work.")

    return Settings(
        mongo_uri=mongo_uri.strip(),
        db_name=db_name.strip(),
        secret_key=secret_key,
        credential_encryption_key=encryption_key,
        gemini_configured=gemini_configured,
    )


# Validated once at import, i.e. at application startup.
settings = load_settings(os.environ)

# Backwards-compatible module-level names used across the codebase.
MONGO_URI = settings.mongo_uri
DB_NAME = settings.db_name
SECRET_KEY = settings.secret_key

# Legacy global email credentials (kept for backward compat / admin fallback)
EMAIL_USER = os.getenv("EMAIL_USER", "")
EMAIL_PASS = os.getenv("EMAIL_PASS", "")

CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME")
CLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY")
CLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET")
CLOUDINARY_UPLOAD_FOLDER = os.getenv("CLOUDINARY_UPLOAD_FOLDER", "hackrx_documents")


def init_db():
    connect(db=settings.db_name, host=settings.mongo_uri)
    print("MongoDB connected")
