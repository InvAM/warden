from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from orgs.models import Invitation, Membership, Organization

from .models import User

# Domains anyone can get an address in: an organization cannot let them join by domain.
PUBLIC_EMAIL_DOMAINS = {
    "gmail.com",
    "googlemail.com",
    "hotmail.com",
    "hotmail.es",
    "outlook.com",
    "outlook.es",
    "live.com",
    "msn.com",
    "yahoo.com",
    "yahoo.es",
    "icloud.com",
    "me.com",
    "proton.me",
    "protonmail.com",
    "aol.com",
    "gmx.com",
}


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower() if "@" in email else ""


def domain_allowed(email: str) -> bool:
    """The global gate (`ALLOWED_EMAIL_DOMAINS`): who can have an account on their own."""
    allowed = settings.ALLOWED_EMAIL_DOMAINS
    return not allowed or email_domain(email) in allowed


def org_allows_domain(organization: Organization, email: str) -> bool:
    domain = email_domain(email)
    return bool(domain) and domain in (organization.allowed_domains or [])


def domain_organizations(email: str) -> list[Organization]:
    """Organizations whose own email domains include this email's (they let it join on login)."""
    domain = email_domain(email)
    if not domain or domain in PUBLIC_EMAIL_DOMAINS:
        return []
    return [org for org in Organization.objects.exclude(allowed_domains=[]) if domain in (org.allowed_domains or [])]


def may_sign_in(email: str) -> bool:
    """Who may sign in: the global domains, anyone explicitly invited (or already a member), people in an
    organization's own domains, and Pattern platform users."""
    email = email.strip().lower()
    if domain_allowed(email):
        return True
    if Invitation.objects.filter(email=email).exists():
        return True
    user = User.objects.filter(email=email).first()
    if user is not None:
        active = Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())
        if Membership.objects.filter(active, user=user).exists():
            return True
        from access.platform import platform_role

        if platform_role(user) is not None:
            return True
    return bool(domain_organizations(email))


def serialize_user(user: User) -> dict:
    from access.platform import platform_role

    return {
        "id": user.pk,
        "email": user.email,
        "name": user.display_name,
        "picture": user.picture or None,
        "platformRole": platform_role(user),
    }


@transaction.atomic
def upsert_user(email: str, name: str = "", picture: str = "") -> User:
    """Create or update the user for a verified email, accept their pending invitations and join the
    organizations that allow their email domain."""
    email = email.strip().lower()
    user = User.objects.filter(email=email).first()
    if user is None:
        user = User.objects.create_user(email=email, name=name[:150], picture=picture[:500])
    else:
        changed = []
        if name and user.name != name[:150]:
            user.name = name[:150]
            changed.append("name")
        if picture and user.picture != picture[:500]:
            user.picture = picture[:500]
            changed.append("picture")
        if changed:
            user.save(update_fields=changed)
    accept_invitations(user)
    join_domain_organizations(user)
    return user


def accept_invitations(user: User) -> int:
    accepted = 0
    for invitation in Invitation.objects.select_for_update().filter(email=user.email):
        try:
            with transaction.atomic():
                Membership.objects.get_or_create(
                    organization_id=invitation.organization_id,
                    user=user,
                    defaults={
                        "role": invitation.role,
                        "is_external": invitation.is_external,
                        "provider": invitation.provider,
                        "expires_at": invitation.expires_at,
                        "platform_managed": invitation.platform_managed,
                    },
                )
        except IntegrityError:  # pragma: no cover - concurrent acceptance
            pass
        invitation.delete()
        accepted += 1
    return accepted


def join_domain_organizations(user: User) -> int:
    """Join (with each one's `domain_default_role`) the organizations that allow the user's email domain and
    that the user is not in. People removed from the organization (or whose access expired) are not added back
    by domain: the audit log remembers it."""
    from access import audit
    from access.models import AuditLogEntry

    joined = 0
    for organization in domain_organizations(user.email):
        if Membership.objects.filter(organization=organization, user=user).exists():
            continue
        removed = AuditLogEntry.objects.filter(
            organization=organization,
            target_type="user",
            target_id=str(user.pk),
            action__in=["member.remove", "member.expired"],
        )
        if removed.exists():
            continue
        try:
            with transaction.atomic():
                Membership.objects.create(organization=organization, user=user, role=organization.domain_default_role)
        except IntegrityError:  # pragma: no cover - concurrent login
            continue
        data = {"role": organization.domain_default_role, "domain": email_domain(user.email)}
        audit.log(None, organization, "member.domain_join", target=user, data=data, actor=user)
        joined += 1
    return joined
