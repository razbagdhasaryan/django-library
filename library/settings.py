"""Settings shared by the local reader app and the production WSGI service."""

import os
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = os.getenv("DJANGO_DEBUG", "True").lower() in {"1", "true", "yes"}
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError("DJANGO_SECRET_KEY must be set when DEBUG is False.")
    SECRET_KEY = "django-insecure-local-development-only-key-not-for-deployment"
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# WhiteNoise serves static files in production; runserver handles them in development.
if not DEBUG:
    MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")

ROOT_URLCONF = "library.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.site",
            ],
        },
    },
]

WSGI_APPLICATION = "library.wsgi.application"


if os.getenv("DB_NAME"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME"),
            "USER": os.getenv("DB_USER"),
            "PASSWORD": os.getenv("DB_PASSWORD"),
            "HOST": os.getenv("DB_HOST", "localhost"),
            "PORT": os.getenv("DB_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.getenv("DB_SQLITE_PATH", BASE_DIR / "db.sqlite3"),
            "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 20},
        }
    }


AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("hy", "Հայերեն")]
LOCALE_PATHS = [BASE_DIR / "locale"]

TIME_ZONE = os.getenv("DJANGO_TIME_ZONE", "Asia/Yerevan")

USE_I18N = True

USE_TZ = True

MEDIA_URL = "/media/"
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", BASE_DIR / "media"))


STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        # Hashed, compressed files in production; plain storage while developing.
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        ),
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOAN_PERIOD_DAYS = int(os.getenv("LOAN_PERIOD_DAYS", "14"))
FINE_PER_DAY = Decimal(os.getenv("FINE_PER_DAY", "0.50"))  # per overdue day
MAX_ACTIVE_LOANS = int(os.getenv("MAX_ACTIVE_LOANS", "5"))  # per member, or per phone number for guests
ALLOW_GUEST_BORROWING = os.getenv("ALLOW_GUEST_BORROWING", "True").lower() in {"1", "true", "yes"}
HOLD_HOURS = int(os.getenv("HOLD_HOURS", "48"))

DEMO_MODE = os.getenv("DEMO_MODE", "True").lower() in {"1", "true", "yes"}

# Authentication
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
# Stock ModelBackend + lock-out after repeated failures; covers /login/ and /admin/ (core/lockout.py).
AUTHENTICATION_BACKENDS = ["core.lockout.LockoutBackend"]

# Abuse protection (core/throttle.py). A value of 0 disables that limit.
LOGIN_MAX_FAILURES = int(os.getenv("LOGIN_MAX_FAILURES", "5"))  # per address + username
LOGIN_MAX_FAILURES_PER_IP = int(os.getenv("LOGIN_MAX_FAILURES_PER_IP", "20"))  # per address, any username
LOGIN_LOCKOUT_MINUTES = int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15"))
BORROW_RATE_LIMIT = int(os.getenv("BORROW_RATE_LIMIT", "5"))  # guest loans per address
BORROW_RATE_WINDOW_MINUTES = int(os.getenv("BORROW_RATE_WINDOW_MINUTES", "60"))
REGISTER_RATE_LIMIT = int(os.getenv("REGISTER_RATE_LIMIT", "5"))  # sign-ups per address
REGISTER_RATE_WINDOW_MINUTES = int(os.getenv("REGISTER_RATE_WINDOW_MINUTES", "60"))
TRUSTED_PROXY_COUNT = int(os.getenv("TRUSTED_PROXY_COUNT", "0"))
PASSWORD_RESET_RATE_LIMIT = int(os.getenv("PASSWORD_RESET_RATE_LIMIT", "5"))
PASSWORD_RESET_RATE_WINDOW_MINUTES = int(os.getenv("PASSWORD_RESET_RATE_WINDOW_MINUTES", "60"))
PASSWORD_RESET_EMAIL_LIMIT = int(os.getenv("PASSWORD_RESET_EMAIL_LIMIT", "3"))
PASSWORD_RESET_TIMEOUT = int(os.getenv("PASSWORD_RESET_TIMEOUT", "3600"))

EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend",
)
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() in {"1", "true", "yes"}
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Folio <no-reply@localhost>")

# Reverse-proxy / HTTPS hardening (only when DEBUG is off)
CSRF_TRUSTED_ORIGINS = [
    o.strip() for o in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()
]
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.getenv("DJANGO_SECURE_SSL_REDIRECT", "True").lower() in {"1", "true", "yes"}
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = os.getenv("DJANGO_HSTS_PRELOAD", "False").lower() in {"1", "true", "yes"}
    SECURE_CONTENT_TYPE_NOSNIFF = True

CONTACT_RATE_LIMIT = int(os.getenv("CONTACT_RATE_LIMIT", "6"))
CONTACT_RATE_WINDOW_MINUTES = int(os.getenv("CONTACT_RATE_WINDOW_MINUTES", "60"))
FINE_CURRENCY = os.getenv("FINE_CURRENCY", "AMD")

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000")
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "8"))
EMAIL_MESSAGE_ID_DOMAIN = os.getenv("EMAIL_MESSAGE_ID_DOMAIN", urlsplit(PUBLIC_BASE_URL).hostname or "localhost")
EMAIL_MAX_ATTEMPTS = int(os.getenv("EMAIL_MAX_ATTEMPTS", "5"))
EMAIL_BATCH_SIZE = int(os.getenv("EMAIL_BATCH_SIZE", "100"))
EMAIL_RETRY_BASE_SECONDS = int(os.getenv("EMAIL_RETRY_BASE_SECONDS", "60"))
EMAIL_RETRY_MAX_SECONDS = int(os.getenv("EMAIL_RETRY_MAX_SECONDS", "3600"))
EMAIL_LEASE_SECONDS = int(os.getenv("EMAIL_LEASE_SECONDS", "300"))
SCHEDULER_MAX_AGE_SECONDS = int(os.getenv("SCHEDULER_MAX_AGE_SECONDS", "900"))
HEALTH_REQUIRE_SCHEDULER = os.getenv("HEALTH_REQUIRE_SCHEDULER", "False").lower() in {"1", "true", "yes"}
HEALTH_REQUIRE_SCHEMA = os.getenv("HEALTH_REQUIRE_SCHEMA", "False").lower() in {"1", "true", "yes"}
JOB_HISTORY_DAYS = int(os.getenv("JOB_HISTORY_DAYS", "30"))

REQUIRE_VERIFIED_MEMBERSHIP = os.getenv("REQUIRE_VERIFIED_MEMBERSHIP", "False" if DEBUG or DEMO_MODE else "True").lower() in {"1", "true", "yes"}
BLOCK_BORROWING_ON_OVERDUE = os.getenv("BLOCK_BORROWING_ON_OVERDUE", "False").lower() in {"1", "true", "yes"}
BLOCK_BORROWING_ON_OUTSTANDING = os.getenv("BLOCK_BORROWING_ON_OUTSTANDING", "False").lower() in {"1", "true", "yes"}
MAX_OUTSTANDING_BALANCE = Decimal(os.getenv("MAX_OUTSTANDING_BALANCE", "0"))
MEMBER_RESERVATION_RATE_LIMIT = int(os.getenv("MEMBER_RESERVATION_RATE_LIMIT", "20"))
MEMBER_RESERVATION_RATE_WINDOW_MINUTES = int(os.getenv("MEMBER_RESERVATION_RATE_WINDOW_MINUTES", "60"))

DISCOVERY_ENABLED = os.getenv("DISCOVERY_ENABLED", "True").lower() in {"1", "true", "yes"}
DISCOVERY_USER_AGENT = os.getenv("DISCOVERY_USER_AGENT", "Folio/6.0")
DISCOVERY_CONTACT_EMAIL = os.getenv("DISCOVERY_CONTACT_EMAIL", "")
DISCOVERY_TIMEOUT_SECONDS = float(os.getenv("DISCOVERY_TIMEOUT_SECONDS", "10"))
DISCOVERY_CACHE_TTL_SECONDS = int(os.getenv("DISCOVERY_CACHE_TTL_SECONDS", "43200"))
DISCOVERY_CACHE_MAX_ENTRIES = int(os.getenv("DISCOVERY_CACHE_MAX_ENTRIES", "1500"))
DISCOVERY_MIN_INTERVAL_SECONDS = float(os.getenv("DISCOVERY_MIN_INTERVAL_SECONDS", "1.0"))
DISCOVERY_STALE_MAX_SECONDS = int(os.getenv("DISCOVERY_STALE_MAX_SECONDS", "604800"))
DISCOVERY_CACHE_FAILURE_TTL_SECONDS = int(os.getenv("DISCOVERY_CACHE_FAILURE_TTL_SECONDS", "60"))
EXTERNAL_SAVED_LIMIT = int(os.getenv("EXTERNAL_SAVED_LIMIT", "200"))
ACQUISITION_DAILY_LIMIT = int(os.getenv("ACQUISITION_DAILY_LIMIT", "20"))
ACQUISITION_OPEN_LIMIT = int(os.getenv("ACQUISITION_OPEN_LIMIT", "20"))

# Folio 6: documented API, bounded catalogue ML, optional shared cache/monitoring.
INSTALLED_APPS += ['rest_framework', 'drf_spectacular', 'drf_spectacular_sidecar']
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework.authentication.SessionAuthentication'],
    'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated'],
    'DEFAULT_RENDERER_CLASSES': ['rest_framework.renderers.JSONRenderer'],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 24,
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'DEFAULT_THROTTLE_CLASSES': ['rest_framework.throttling.AnonRateThrottle', 'rest_framework.throttling.UserRateThrottle'],
    'DEFAULT_THROTTLE_RATES': {'anon': os.getenv('FOLIO_DEV_API_ANON_RATE', '60/minute') if DEBUG else '60/minute', 'user': '120/minute', 'smart': '20/minute'},
    'NUM_PROXIES': TRUSTED_PROXY_COUNT,
}
SPECTACULAR_SETTINGS = {
    'TITLE': 'Folio Library API', 'VERSION': '6.0.0',
    'DESCRIPTION': 'Versioned library catalogue, own loans, reservations and reading list. Session authentication and CSRF for writes.',
    'SERVE_INCLUDE_SCHEMA': False, 'SWAGGER_UI_DIST': 'SIDECAR', 'SWAGGER_UI_FAVICON_HREF': 'SIDECAR',
    'REDOC_DIST': 'SIDECAR',
}
SMART_CATALOGUE_LIMIT = max(100, min(5000, int(os.getenv('SMART_CATALOGUE_LIMIT', '2000'))))
SMART_CATALOGUE_TTL = max(30, min(900, int(os.getenv('SMART_CATALOGUE_TTL', '120'))))
REDIS_URL = os.getenv('REDIS_URL', '').strip()
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'folio-v6'}}
if REDIS_URL:
    CACHES['default'] = {'BACKEND': 'django.core.cache.backends.redis.RedisCache', 'LOCATION': REDIS_URL,
                         'OPTIONS': {'socket_connect_timeout': 2, 'socket_timeout': 2}}
SENTRY_DSN = os.getenv('SENTRY_DSN', '').strip()
if SENTRY_DSN:
    import sentry_sdk
    from library.monitoring import scrub_event
    sentry_sdk.init(dsn=SENTRY_DSN, send_default_pii=False, traces_sample_rate=0,
                    max_request_body_size='never', before_send=scrub_event,
                    environment=os.getenv('SENTRY_ENVIRONMENT', 'production'))

PUBLIC_DEMO_READ_ONLY = os.getenv('PUBLIC_DEMO_READ_ONLY', 'False').lower() in {'1', 'true', 'yes'}
if PUBLIC_DEMO_READ_ONLY and not DEMO_MODE:
    raise RuntimeError('PUBLIC_DEMO_READ_ONLY requires DEMO_MODE=True.')
# Insert before auth and view execution. Static files remain handled by WhiteNoise.
MIDDLEWARE.insert(2 if not DEBUG else 1, 'library.demo.PublicDemoReadOnlyMiddleware')
