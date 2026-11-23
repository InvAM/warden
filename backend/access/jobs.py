"""Periodic jobs of the platform access model."""

from django.utils import timezone

from orgs.models import Membership
from warden.api import iso

from . import audit


def expire_memberships() -> int:
    """Remove memberships whose `expires_at` passed (they already stopped granting access at that moment)."""
    removed = 0
    for membership in Membership.objects.filter(expires_at__lte=timezone.now()).select_related("organization", "user"):
        data = {"role": membership.role, "expiresAt": iso(membership.expires_at)}
        if membership.provider:
            data["provider"] = membership.provider
        audit.log(None, membership.organization, "member.expired", target=membership, data=data, actor=None)
        membership.delete()
        removed += 1
    return removed
