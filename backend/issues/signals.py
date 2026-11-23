"""Clean up a user's issue-workflow state in an organization when they leave it."""

from django.db.models.signals import post_delete
from django.dispatch import receiver

from orgs.models import Membership

from .models import Issue, IssueBookmark, IssueSubscription, PinnedSearch, RecentSearch, SavedSearch, SearchVisibility


@receiver(post_delete, sender=Membership, dispatch_uid="issues_workflow_membership_removed")
def membership_removed(sender, instance: Membership, **kwargs):
    org_id, user_id = instance.organization_id, instance.user_id
    in_org = {"issue__project__organization_id": org_id, "user_id": user_id}
    Issue.objects.filter(project__organization_id=org_id, assigned_to_id=user_id).update(assigned_to=None)
    IssueBookmark.objects.filter(**in_org).delete()
    IssueSubscription.objects.filter(**in_org).delete()
    PinnedSearch.objects.filter(project__organization_id=org_id, user_id=user_id).delete()
    RecentSearch.objects.filter(project__organization_id=org_id, user_id=user_id).delete()
    SavedSearch.objects.filter(organization_id=org_id, owner_id=user_id, visibility=SearchVisibility.OWNER).delete()
