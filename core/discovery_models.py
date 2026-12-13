"""Disposable discovery metadata; these tables never represent library stock."""

from django.db import models
from django.utils import timezone


class DiscoveryCacheEntry(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    kind = models.CharField(max_length=8, choices=[("search", "Search"), ("work", "Work")])
    payload = models.JSONField(default=dict)
    fetched_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    stale_until = models.DateTimeField(null=True, blank=True)
    refresh_until = models.DateTimeField(null=True, blank=True)
    refresh_token = models.UUIDField(null=True, blank=True, editable=False)
    failure_until = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=32, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["updated_at", "key"]

    def __str__(self):
        return f"{self.kind}: {self.key[:12]}"


class DiscoveryProviderState(models.Model):
    provider = models.CharField(max_length=24, primary_key=True, default="openlibrary")
    next_request_at = models.DateTimeField(default=timezone.now)
    cooldown_until = models.DateTimeField(null=True, blank=True)
    lease = models.UUIDField(null=True, blank=True, editable=False)
    lease_until = models.DateTimeField(null=True, blank=True)
    last_request_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=32, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.provider
