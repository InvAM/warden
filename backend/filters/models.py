from django.db import models

from orgs.models import Project


class FilterReason(models.TextChoices):
    BROWSER_EXTENSIONS = "browser_extensions", "Extensiones del navegador"
    LOCALHOST = "localhost", "Localhost"
    WEB_CRAWLERS = "web_crawlers", "Rastreadores web"
    LEGACY_BROWSERS = "legacy_browsers", "Navegadores antiguos"
    ERROR_MESSAGES = "error_messages", "Mensaje de error"
    RELEASES = "releases", "Release"
    ENVIRONMENTS = "environments", "Entorno"
    IP_ADDRESSES = "ip_addresses", "Dirección IP"


class LegacyBrowser(models.TextChoices):
    IE_PRE_9 = "ie_pre_9", "Internet Explorer 8 o anterior"
    IE9 = "ie9", "Internet Explorer 9"
    IE10 = "ie10", "Internet Explorer 10"
    IE11 = "ie11", "Internet Explorer 11"
    SAFARI_PRE_6 = "safari_pre_6", "Safari 5 o anterior"
    OPERA_PRE_15 = "opera_pre_15", "Opera 14 o anterior (Presto)"
    OPERA_MINI_PRE_8 = "opera_mini_pre_8", "Opera Mini 7 o anterior"
    ANDROID_PRE_4 = "android_pre_4", "Navegador de Android 3 o anterior"
    EDGE_PRE_79 = "edge_pre_79", "Edge clásico (EdgeHTML)"


class InboundFilterConfig(models.Model):
    """Per-project inbound data filters, applied before rate limiting (filtered events are not stored)."""

    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="inbound_filters")
    browser_extensions = models.BooleanField(default=False)
    localhost = models.BooleanField(default=False)
    web_crawlers = models.BooleanField(default=False)
    legacy_browsers = models.BooleanField(default=False)
    # Subset of LegacyBrowser values filtered when `legacy_browsers` is on.
    legacy_browser_list = models.JSONField(default=list, blank=True)
    error_messages = models.JSONField(default=list, blank=True)  # globs
    releases = models.JSONField(default=list, blank=True)  # globs
    environments = models.JSONField(default=list, blank=True)  # exact names (case-insensitive)
    blocked_ips = models.JSONField(default=list, blank=True)  # IPs or CIDR networks
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "filtros de entrada"
        verbose_name_plural = "filtros de entrada"

    def __str__(self) -> str:
        return f"Filtros de {self.project}"


class FilteredStat(models.Model):
    """Events discarded by an inbound filter, per project, UTC day and reason."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="filtered_stats")
    date = models.DateField()
    reason = models.CharField(max_length=20, choices=FilterReason.choices)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "date", "reason"], name="uniq_filtered_stat")]
        indexes = [models.Index(fields=["date"])]

    def __str__(self) -> str:
        return f"{self.project} · {self.date} · {self.reason}: {self.count}"
