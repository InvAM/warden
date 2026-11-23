import secrets
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.db import models
from django.utils.text import slugify

PLATFORMS = [
    "javascript",
    "react",
    "nextjs",
    "vue",
    "angular",
    "node",
    "express",
    "python",
    "django",
    "flask",
    "fastapi",
    "php",
    "laravel",
    "java",
    "spring",
    "dotnet",
    "go",
    "ruby",
    "react-native",
    "flutter",
    "android",
    "apple",
    "other",
]

# Slugs that would collide with SPA / server routes.
RESERVED_ORG_SLUGS = {
    "api",
    "static",
    "assets",
    "login",
    "logout",
    "django-admin",
    "admin",
    "new",
    "settings",
    "agent",
    "loki",
    "otlp",
}
RESERVED_PROJECT_SLUGS = {"settings", "projects", "issues", "new", "members", "servers", "plataforma"}


def unique_slug(name: str, queryset, reserved: set[str], max_length: int = 50, fallback: str = "item") -> str:
    base = slugify(name)[:max_length].strip("-") or fallback
    candidate, n = base, 1
    while candidate in reserved or queryset.filter(slug=candidate).exists():
        n += 1
        suffix = f"-{n}"
        candidate = f"{base[: max_length - len(suffix)]}{suffix}"
    return candidate


class Role(models.TextChoices):
    OWNER = "owner", "Owner"
    ADMIN = "admin", "Admin"
    # Stored as "member" (the original name); shown as "Developer" in the UI.
    MEMBER = "member", "Developer"
    # Read-only everywhere (see `warden.api.get_membership`).
    VIEWER = "viewer", "Viewer"


ROLE_RANK = {Role.VIEWER: 1, Role.MEMBER: 2, Role.ADMIN: 3, Role.OWNER: 4}


def role_at_least(role: str, minimum: str) -> bool:
    return ROLE_RANK.get(role, 0) >= ROLE_RANK[minimum]


# Roles an organization may give to people who join through one of its email domains.
DOMAIN_JOIN_ROLES = [(Role.VIEWER, "Viewer"), (Role.MEMBER, "Developer")]


class Organization(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=50, unique=True)
    # True: every member sees every project. False: `member`s only see the projects of their teams.
    open_membership = models.BooleanField(default=True)
    # The platform (Warden) is run by Pattern: shows the "administrada por Pattern" note. Only a Pattern admin
    # changes it.
    managed_by_pattern = models.BooleanField(default=True)
    # Verified emails in these domains join the organization on login, with `domain_default_role`.
    allowed_domains = models.JSONField(default=list, blank=True)
    domain_default_role = models.CharField(max_length=10, choices=DOMAIN_JOIN_ROLES, default=Role.VIEWER)
    # Lowest data retention (days) the organization may set; None = each kind's default. Only a Pattern admin
    # changes it or goes below it.
    min_retention_days = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "organización"
        verbose_name_plural = "organizaciones"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(self.name, Organization.objects.all(), RESERVED_ORG_SLUGS, fallback="org")
        super().save(*args, **kwargs)


class ExternalAccess(models.Model):
    """Fields shared by memberships and invitations of people from outside the client (e.g. Pattern devs)."""

    is_external = models.BooleanField(default=False)
    provider = models.CharField(max_length=64, blank=True)
    # The membership stops granting access at this moment (the worker then removes it).
    expires_at = models.DateTimeField(null=True, blank=True)
    # A seat managed by the platform (Pattern): only a Pattern admin changes or removes it.
    platform_managed = models.BooleanField(default=False)

    class Meta:
        abstract = True


class Membership(ExternalAccess):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "user"], name="uniq_membership")]

    def __str__(self) -> str:
        return f"{self.user} @ {self.organization} ({self.role})"


class Invitation(ExternalAccess):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="invitations")
    email = models.EmailField()
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    created_at = models.DateTimeField(auto_now_add=True)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "email"], name="uniq_invitation")]
        indexes = [models.Index(fields=["email"])]

    def __str__(self) -> str:
        return f"{self.email} -> {self.organization}"

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)


class Project(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="projects")
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=50)
    platform = models.CharField(max_length=20, choices=[(p, p) for p in PLATFORMS], default="other")
    issue_counter = models.PositiveIntegerField(default=0)
    # Events accepted per minute; None = WARDEN_DEFAULT_RATE_LIMIT, 0 = unlimited.
    rate_limit_per_minute = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "slug"], name="uniq_project_slug")]
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.organization.slug}/{self.slug}"

    def save(self, *args, **kwargs):
        if not self.slug:
            qs = Project.objects.filter(organization_id=self.organization_id)
            self.slug = unique_slug(self.name, qs, RESERVED_PROJECT_SLUGS, fallback="project")
        super().save(*args, **kwargs)

    @property
    def short_prefix(self) -> str:
        return self.slug.upper()


def generate_public_key() -> str:
    return secrets.token_hex(16)


def build_dsn(public_key: str, project_id: int) -> str:
    """`{scheme}://{public_key}@{host}{path_prefix}/{project_id}` (Sentry DSN format)."""
    parts = urlsplit(settings.WARDEN_PUBLIC_URL)
    host = parts.netloc.rsplit("@", 1)[-1]
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme, f"{public_key}@{host}", f"{path}/{project_id}", "", ""))


class ProjectKey(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="keys")
    label = models.CharField(max_length=64, default="Default")
    public_key = models.CharField(max_length=32, unique=True, default=generate_public_key)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.project} · {self.label}"

    @property
    def dsn(self) -> str:
        return build_dsn(self.public_key, self.project_id)


class RateLimitWindow(models.Model):
    """Events received by a project in one wall-clock minute (shared by every gunicorn worker)."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="rate_windows")
    window_start = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "window_start"], name="uniq_rate_window")]

    def __str__(self) -> str:
        return f"{self.project} · {self.window_start:%H:%M} · {self.count}"


class AlertSettings(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, related_name="alert_settings")
    notify_new_issue = models.BooleanField(default=True)
    notify_regression = models.BooleanField(default=True)
    email_all_members = models.BooleanField(default=False)
    email_recipients = models.JSONField(default=list, blank=True)
    slack_webhook_url = models.URLField(max_length=500, blank=True)
    webhook_url = models.URLField(max_length=500, blank=True)

    class Meta:
        verbose_name = "configuración de alertas"
        verbose_name_plural = "configuraciones de alertas"

    def __str__(self) -> str:
        return f"Alertas de {self.project}"


RESERVED_TEAM_SLUGS = {"new"}


class TeamRole(models.TextChoices):
    ADMIN = "admin", "Admin"
    MEMBER = "member", "Member"


class Team(models.Model):
    """A group of members with access to some projects (only matters when `open_membership` is off)."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="teams")
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=50)
    projects = models.ManyToManyField(Project, related_name="teams", blank=True)
    # SCIM `externalId` when the team is provisioned as a group by an identity provider.
    external_id = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "slug"], name="uniq_team_slug")]
        ordering = ["name", "id"]
        verbose_name = "equipo"
        verbose_name_plural = "equipos"

    def __str__(self) -> str:
        return f"{self.organization.slug}/{self.slug}"

    def save(self, *args, **kwargs):
        if not self.slug:
            qs = Team.objects.filter(organization_id=self.organization_id)
            self.slug = unique_slug(self.name, qs, RESERVED_TEAM_SLUGS, fallback="team")
        super().save(*args, **kwargs)


class TeamMembership(models.Model):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="team_memberships")
    role = models.CharField(max_length=10, choices=TeamRole.choices, default=TeamRole.MEMBER)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["team", "user"], name="uniq_team_membership")]

    def __str__(self) -> str:
        return f"{self.user} @ {self.team} ({self.role})"
