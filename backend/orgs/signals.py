from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Membership, TeamMembership


@receiver(post_delete, sender=Membership, dispatch_uid="orgs.membership_cleanup_teams")
def remove_team_memberships(sender, instance: Membership, **kwargs):
    """Leaving an organization also removes the person from its teams."""
    TeamMembership.objects.filter(team__organization_id=instance.organization_id, user_id=instance.user_id).delete()
