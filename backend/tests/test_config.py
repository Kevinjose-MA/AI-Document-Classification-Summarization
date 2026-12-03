"""P0.2: configuration is validated at startup; no credential has a hard-coded fallback."""
import ast
import logging
import os
import pathlib
import subprocess
import sys

import pytest
from cryptography.fernet import Fernet

from app.core import config
from app.core.config import ConfigurationError, MIN_SECRET_KEY_BYTES, load_settings

BACKEND = pathlib.Path(__file__).resolve().parents[1]

# Recognisable fake values so tests can assert they never appear in messages.
FAKE_URI = "mongodb+srv://fakeuser:FAKE-PASSWORD-123@cluster.example.invalid/db"
FAKE_SECRET = "S" * 40 + "-fake-secret-marker"
FAKE_FERNET = Fernet.generate_key().decode()


def env(**overrides):
    base = {
        "MONGO_URI": FAKE_URI,
        "DB_NAME": "docuflow_test",
        "SECRET_KEY": FAKE_SECRET,
        "CREDENTIAL_ENCRYPTION_KEY": FAKE_FERNET,
        "GEMINI_API": "fake-gemini-key",
    }
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


def error_for(**overrides) -> str:
    with pytest.raises(ConfigurationError) as e:
        load_settings(env(**overrides))
    return str(e.value)


def assert_no_values_leaked(text: str):
    for secret in (FAKE_URI, "FAKE-PASSWORD-123", FAKE_SECRET, FAKE_FERNET, "fake-gemini-key"):
        assert secret not in text


# ── Valid configuration ───────────────────────────────────────────────────────
def test_valid_configuration_loads():
    s = load_settings(env())
    assert s.mongo_uri == FAKE_URI and s.db_name == "docuflow_test"
    assert s.secret_key == FAKE_SECRET and s.credential_encryption_key == FAKE_FERNET
    assert s.gemini_configured is True


def test_settings_repr_hides_secrets():
    s = load_settings(env())
    assert_no_values_leaked(repr(s))
    assert_no_values_leaked(str(s))
    assert "docuflow_test" in repr(s)


def test_secret_key_is_used_byte_for_byte():
    """No stripping/normalisation: existing JWTs signed with the Render key stay valid."""
    padded = " " + "k" * 40 + " "
    assert load_settings(env(SECRET_KEY=padded)).secret_key == padded


def test_plain_mongodb_scheme_accepted():
    assert load_settings(env(MONGO_URI="mongodb://localhost:27017")).mongo_uri.startswith("mongodb://")


# ── Missing ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name", ["MONGO_URI", "DB_NAME", "SECRET_KEY", "CREDENTIAL_ENCRYPTION_KEY"])
@pytest.mark.parametrize("value", [None, "", "   "])
def test_each_required_variable_missing_or_blank(name, value):
    msg = error_for(**{name: value})
    assert f"{name} is not set" in msg
    assert_no_values_leaked(msg)


def test_all_problems_reported_together():
    msg = error_for(MONGO_URI=None, SECRET_KEY="short", CREDENTIAL_ENCRYPTION_KEY="nope")
    assert "MONGO_URI is not set" in msg
    assert "SECRET_KEY must be at least" in msg
    assert "CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key" in msg


def test_missing_gemini_is_a_warning_not_an_error(caplog):
    with caplog.at_level(logging.WARNING, logger="CONFIG"):
        s = load_settings(env(GEMINI_API=None))
    assert s.gemini_configured is False
    assert any("GEMINI_API is not set" in r.message for r in caplog.records)


def test_numbered_gemini_keys_count_as_configured():
    assert load_settings(env(GEMINI_API=None, GEMINI_API_1="k")).gemini_configured is True


# ── Invalid ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("length", [1, 14, MIN_SECRET_KEY_BYTES - 1])
def test_short_secret_key_rejected(length):
    msg = error_for(SECRET_KEY="x" * length)
    assert f"at least {MIN_SECRET_KEY_BYTES} bytes" in msg
    assert "x" * length not in msg


def test_secret_key_length_counted_in_bytes():
    assert load_settings(env(SECRET_KEY="x" * MIN_SECRET_KEY_BYTES)).secret_key
    # 11 Malayalam characters = 33 UTF-8 bytes -> accepted although only 11 characters
    assert load_settings(env(SECRET_KEY="മ" * 11)).secret_key


@pytest.mark.parametrize("uri", ["http://cluster.example/db", "localhost:27017",
                                 "postgres://u:p@h/db", "FAKE-PASSWORD-123"])
def test_invalid_mongo_uri_rejected_without_echoing_it(uri):
    msg = error_for(MONGO_URI=uri)
    assert "MONGO_URI must start with" in msg
    assert uri not in msg


@pytest.mark.parametrize("name", ["bad name", "a/b", "a.b", "a$b", "x" * 64])
def test_invalid_db_name_rejected(name):
    assert "DB_NAME is not a valid MongoDB database name" in error_for(DB_NAME=name)


@pytest.mark.parametrize("key", [
    "not-a-fernet-key",
    "A" * 44,                                   # right length, decodes to wrong key bytes? still 32 bytes
    Fernet.generate_key().decode()[:-4],       # truncated
    "c3VwZXJzZWNyZXQxMjM=",                    # base64 of a short secret
])
def test_invalid_fernet_key_rejected(key):
    try:
        Fernet(key.encode())
        pytest.skip("value happens to be a structurally valid Fernet key")
    except (ValueError, TypeError):
        pass
    msg = error_for(CREDENTIAL_ENCRYPTION_KEY=key)
    assert "CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key" in msg
    assert key not in msg


def test_validation_matches_encryption_module_round_trip():
    """The active (harness) key passes validation AND works in app.core.encryption."""
    from app.core.encryption import decrypt_password, encrypt_password
    assert decrypt_password(encrypt_password("imap-pass")) == "imap-pass"
    assert config.settings.credential_encryption_key == os.environ["CREDENTIAL_ENCRYPTION_KEY"]


# ── No hard-coded fallbacks anywhere ──────────────────────────────────────────
SENSITIVE = {"MONGO_URI", "SECRET_KEY", "CREDENTIAL_ENCRYPTION_KEY", "DB_NAME"}


def _getenv_defaults(path: pathlib.Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("getenv", "get") and len(node.args) >= 2
                and isinstance(node.args[0], ast.Constant) and node.args[0].value in SENSITIVE):
            yield path, node.args[0].value, node.lineno


def test_no_source_file_defaults_a_credential():
    offenders = [
        f"{p.relative_to(BACKEND)}:{line} ({name})"
        for p in list((BACKEND / "app").rglob("*.py")) + list((BACKEND / "scripts").rglob("*.py"))
        for p, name, line in _getenv_defaults(p)
    ]
    assert offenders == []


def test_no_connection_string_literal_in_source():
    """A scheme mention is fine; a scheme followed by a host or credentials is not."""
    import re
    real_uri = re.compile(r"mongodb(?:\+srv)?://[A-Za-z0-9_.%-]")
    for p in list((BACKEND / "app").rglob("*.py")) + list((BACKEND / "scripts").rglob("*.py")):
        assert not real_uri.search(p.read_text(encoding="utf-8")), p


def test_consumers_share_one_source():
    from app.api import auth
    from app.core import security
    from app.services import storage
    assert auth.SECRET_KEY is config.settings.secret_key
    assert security.SECRET_KEY is config.settings.secret_key
    assert storage.MONGO_URI is config.settings.mongo_uri and storage.DB_NAME == config.settings.db_name


# ── Startup behaviour (fresh interpreter, .env loading disabled) ──────────────
def _import_config(extra_env):
    child_env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    child_env.update({"DOTENV_DISABLE": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    child_env.update(extra_env)
    return subprocess.run([sys.executable, "-c", "import app.core.config"],
                          cwd=BACKEND, env=child_env, capture_output=True, text=True, timeout=120)


def test_startup_fails_clearly_when_secret_missing():
    r = _import_config(env(SECRET_KEY=None))
    assert r.returncode != 0
    assert "ConfigurationError" in r.stderr and "SECRET_KEY is not set" in r.stderr
    assert_no_values_leaked(r.stdout + r.stderr)


def test_startup_fails_clearly_when_key_too_short():
    r = _import_config(env(SECRET_KEY="too-short"))
    assert r.returncode != 0 and "SECRET_KEY must be at least 32 bytes" in r.stderr
    assert "too-short" not in r.stderr


def test_startup_succeeds_with_valid_configuration():
    r = _import_config(env())
    assert r.returncode == 0, r.stderr
    assert_no_values_leaked(r.stdout + r.stderr)
