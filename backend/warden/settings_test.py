"""Settings used by the test-suite (pytest.ini). Production-like: DEBUG stays off."""

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("DEBUG", "false")
os.environ.setdefault("ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
os.environ.setdefault("WARDEN_PUBLIC_URL", "https://warden.example.com")
os.environ.setdefault("GOOGLE_CLIENT_ID", "test-client-id.apps.googleusercontent.com")
os.environ.setdefault("ALLOWED_EMAIL_DOMAINS", "pattern.pe")
# Keep tests independent from a locally built frontend.
os.environ.setdefault("WARDEN_FRONTEND_DIST", os.path.join(os.path.dirname(__file__), "_missing_dist"))

from .settings import *  # noqa: E402,F403

MAILERS = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
LOGGING["loggers"]["warden"]["level"] = "WARNING"  # noqa: F405
# Live-server request threads must not keep persistent connections around (test DB teardown).
DATABASES["default"]["CONN_MAX_AGE"] = 0  # noqa: F405
# An in-memory SQLite test database is shared by every live-server request thread through one connection, so
# concurrent requests (e.g. the agent pushing logs and metrics at once) can interleave on it. A file gives each
# thread its own connection, as in production.
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":  # noqa: F405
    DATABASES["default"]["TEST"] = {"NAME": str(BASE_DIR / "test_db.sqlite3")}  # noqa: F405
