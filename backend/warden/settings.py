"""Django settings for Warden.

All configuration comes from environment variables (see docs/SPEC.md and backend/README.md).
"""

import os
from pathlib import Path
from urllib.parse import urlsplit

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ImproperlyConfigured(f"{name} must be an integer") from exc


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# --- Core -------------------------------------------------------------------------------------

DEBUG = env_bool("DEBUG", False)

SECRET_KEY = env_str("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY is required when DEBUG=false")
    SECRET_KEY = "django-insecure-warden-dev-only-key-do-not-use-in-production"

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1")

WARDEN_PUBLIC_URL = env_str("WARDEN_PUBLIC_URL", "http://localhost:8000").rstrip("/")
_public = urlsplit(WARDEN_PUBLIC_URL)
if _public.scheme not in {"http", "https"} or not _public.netloc:
    raise ImproperlyConfigured("WARDEN_PUBLIC_URL must be an absolute http(s) URL")

CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS") or [f"{_public.scheme}://{_public.netloc}"]

GOOGLE_CLIENT_ID = env_str("GOOGLE_CLIENT_ID")
ALLOWED_EMAIL_DOMAINS = [d.lower().lstrip("@") for d in env_list("ALLOWED_EMAIL_DOMAINS")]
# The dev login is only ever available on a DEBUG instance.
WARDEN_DEV_LOGIN = DEBUG and env_bool("WARDEN_DEV_LOGIN", False)
# Organizations are created by Pattern admins (platform role). True lets any signed-in user create one (local
# development); the creator becomes its owner.
WARDEN_OPEN_ORG_CREATION = env_bool("WARDEN_OPEN_ORG_CREATION", False)
# Sign-in links sent by email (no password). In DEBUG without EMAIL_HOST the link is printed to the console.
WARDEN_MAGIC_LINK = env_bool("WARDEN_MAGIC_LINK", False)
WARDEN_MAGIC_LINK_TTL_MINUTES = env_int("WARDEN_MAGIC_LINK_TTL_MINUTES", 15)
WARDEN_MAGIC_LINK_PER_EMAIL_HOUR = env_int("WARDEN_MAGIC_LINK_PER_EMAIL_HOUR", 5)
WARDEN_MAGIC_LINK_PER_IP_HOUR = env_int("WARDEN_MAGIC_LINK_PER_IP_HOUR", 20)
EVENT_RETENTION_DAYS = max(1, env_int("EVENT_RETENTION_DAYS", 30))
AUDIT_LOG_RETENTION_DAYS = max(1, env_int("AUDIT_LOG_RETENTION_DAYS", 365))
TRUST_PROXY = env_bool("TRUST_PROXY", False)

# Ingestion limits (bytes).
WARDEN_MAX_BODY_SIZE = 20 * 1024 * 1024
WARDEN_MAX_DECOMPRESSED_SIZE = 20 * 1024 * 1024
WARDEN_MAX_EVENT_SIZE = 1 * 1024 * 1024
# Events per minute and project unless the project overrides it (0 = unlimited).
WARDEN_DEFAULT_RATE_LIMIT = max(0, env_int("WARDEN_DEFAULT_RATE_LIMIT", 600))

FRONTEND_DIST = Path(env_str("WARDEN_FRONTEND_DIST") or BASE_DIR.parent / "frontend" / "dist")
# Content-Security-Policy on the SPA HTML (inline scripts in index.html are allowed by hash).
WARDEN_CSP = env_bool("WARDEN_CSP", True)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "accounts",
    "orgs",
    "issues",
    "ingest",
    "alerts",
    "feedback",
    "integrations",
    "filters",
    "access",
    "monitors",
    "privacy",
    "apitokens",
    "releases",
    "symbols",
    "sentryapi",
    "replays",
    "profiling",
    "performance",
    "logs",
    "servers",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "access.middleware.PlatformAuditMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "warden.urls"
WSGI_APPLICATION = "warden.wsgi.application"
AUTH_USER_MODEL = "accounts.User"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
# API routes are declared with an optional trailing slash; never redirect POSTs.
APPEND_SLASH = False

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# --- Database ---------------------------------------------------------------------------------

_database_url = env_str("DATABASE_URL")
if _database_url:
    DATABASES = {"default": dj_database_url.parse(_database_url, conn_max_age=60, conn_health_checks=True)}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    # IMMEDIATE transactions avoid "database is locked" upgrades under concurrent ingestion.
    DATABASES["default"].setdefault("OPTIONS", {}).update({"transaction_mode": "IMMEDIATE", "timeout": 20})

# --- Auth / sessions / security ---------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

SESSION_COOKIE_NAME = "warden_session"
SESSION_COOKIE_AGE = 14 * 24 * 3600
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_NAME = "csrftoken"
CSRF_COOKIE_HTTPONLY = False  # the SPA reads it to send X-CSRFToken
CSRF_COOKIE_SAMESITE = "Lax"

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
# Google Identity Services may open a popup that must be able to talk back to the opener.
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin-allow-popups"
X_FRAME_OPTIONS = "DENY"

if TRUST_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = env_int("SECURE_HSTS_SECONDS", 31536000)
    # Only affects subdomains of Warden's own host (e.g. *.warden.patternqa.com).
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", True)
    # Preloading is a decision for the registrable domain, not for this app.
    SECURE_HSTS_PRELOAD = env_bool("SECURE_HSTS_PRELOAD", False)
    # TLS redirects are done by nginx; redirecting here would break plain-HTTP SDK posts in a
    # misconfigured proxy instead of failing loudly.
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", False)
    SILENCED_SYSTEM_CHECKS = [] if SECURE_SSL_REDIRECT else ["security.W008"]
    if not SECURE_HSTS_PRELOAD:
        SILENCED_SYSTEM_CHECKS.append("security.W021")

# --- I18N -------------------------------------------------------------------------------------

LANGUAGE_CODE = "es"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# --- Static files / SPA -----------------------------------------------------------------------

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
# Serve the built SPA (index.html, /assets/*, favicons...) from the site root.
WHITENOISE_ROOT = str(FRONTEND_DIST) if FRONTEND_DIST.is_dir() else None


def _immutable_file_test(path: str, url: str) -> bool:
    # Vite emits content-hashed files under /assets/.
    return url.startswith("/assets/") or url.startswith(STATIC_URL)


WHITENOISE_IMMUTABLE_FILE_TEST = _immutable_file_test

# --- DRF --------------------------------------------------------------------------------------

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["warden.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "warden.api.exception_handler",
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
}

# --- Email ------------------------------------------------------------------------------------

DEFAULT_FROM_EMAIL = env_str("DEFAULT_FROM_EMAIL", "warden@localhost")
SERVER_EMAIL = DEFAULT_FROM_EMAIL
# Django 6.1 mailers. The EMAIL_* environment variables keep their classic names.
_email_backend = env_str("EMAIL_BACKEND") or (
    "django.core.mail.backends.console.EmailBackend"
    if DEBUG and "EMAIL_HOST" not in os.environ
    else "django.core.mail.backends.smtp.EmailBackend"
)
_mailer = {"BACKEND": _email_backend}
if _email_backend.endswith("smtp.EmailBackend"):
    _mailer["OPTIONS"] = {
        "host": env_str("EMAIL_HOST", "localhost"),
        "port": env_int("EMAIL_PORT", 25),
        "username": env_str("EMAIL_HOST_USER"),
        "password": env_str("EMAIL_HOST_PASSWORD"),
        "use_tls": env_bool("EMAIL_USE_TLS", False),
        "timeout": 10,
    }
MAILERS = {"default": _mailer}

# --- Logging ----------------------------------------------------------------------------------

LOG_LEVEL = env_str("LOG_LEVEL", "INFO").upper()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "warden": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
    },
}
