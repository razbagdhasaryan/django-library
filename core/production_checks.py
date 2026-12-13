from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Error, Tags, register
from django.db import DatabaseError


@register(Tags.security, deploy=True)
def production_configuration(app_configs, **kwargs):
    errors = []

    def error(code, message, hint):
        errors.append(Error(message, hint=hint, id=f"core.E{code}"))

    if len(settings.SECRET_KEY) < 50 or settings.SECRET_KEY.startswith(('django-insecure-', 'replace-with-')) or len(set(settings.SECRET_KEY)) < 5:
        error(211, "A strong production secret key is required.", "Generate a fresh random secret key; never reuse the example.")
    if not settings.ALLOWED_HOSTS or '*' in settings.ALLOWED_HOSTS:
        error(212, "Allowed hosts must be explicitly configured.", "List the public domain and the internal health-check host.")
    if not settings.SECURE_SSL_REDIRECT:
        error(213, "HTTPS redirect must be enabled.", "Set DJANGO_SECURE_SSL_REDIRECT=True behind a trusted HTTPS proxy.")
    if settings.DEBUG:
        error(201, "DEBUG is enabled.", "Set DJANGO_DEBUG=False for the deployed service.")
    if settings.DEMO_MODE:
        error(202, "Demo mode is enabled.", "Set DEMO_MODE=False after configuring the library's public details.")
    if settings.EMAIL_BACKEND.endswith(("console.EmailBackend", "locmem.EmailBackend", "dummy.EmailBackend", "filebased.EmailBackend")):
        error(203, "Email delivery is not connected to a mail provider.", "Configure EMAIL_HOST or a production EMAIL_BACKEND.")
    if settings.EMAIL_BACKEND.endswith("smtp.EmailBackend") and not settings.EMAIL_HOST:
        error(204, "The SMTP host is missing.", "Set EMAIL_HOST and provider credentials.")
    public = urlsplit(settings.PUBLIC_BASE_URL)
    if public.scheme != "https" or not public.hostname or public.hostname in {"localhost", "127.0.0.1", "0.0.0.0"} or public.username or public.password:
        error(205, "PUBLIC_BASE_URL must be the public HTTPS origin.", "Use https://your-library-domain, without credentials.")
    if "@localhost" in settings.DEFAULT_FROM_EMAIL or "@" not in settings.DEFAULT_FROM_EMAIL:
        error(206, "The sender address is not configured.", "Set DEFAULT_FROM_EMAIL to a sender verified by your mail provider.")
    if settings.EMAIL_TIMEOUT <= 0 or settings.EMAIL_LEASE_SECONDS < max(60, settings.EMAIL_TIMEOUT * 6):
        error(207, "The email lease is too short for the configured network timeout.", "Keep EMAIL_TIMEOUT positive and EMAIL_LEASE_SECONDS at least six times longer, with a minimum of 60 seconds.")
    if min(settings.EMAIL_MAX_ATTEMPTS, settings.EMAIL_BATCH_SIZE, settings.EMAIL_RETRY_BASE_SECONDS) <= 0:
        error(208, "The delivery retry configuration is invalid.", "Retry attempts, batch size and backoff must be positive.")
    if not settings.DEMO_MODE:
        try:
            from .site_models import LibrarySettings

            site = LibrarySettings.current()
            if not site.is_configured or not site.email or not site.phone or not site.address or not site.opening_hours:
                error(209, "The library's public contact details are incomplete.", "Configure and mark Library settings ready in admin before going live.")
        except DatabaseError:
            error(210, "Library settings cannot be checked before the database is ready.", "Run migrations and configure Library settings, then repeat check_production.")
    return errors
