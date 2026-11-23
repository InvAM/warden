"""Delete a profile's blob when its row is deleted (retention, project deletion cascade, admin)."""

from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Profile
from .storage import get_storage


@receiver(post_delete, sender=Profile, dispatch_uid="profiling.delete_blob")
def delete_profile_blob(sender, instance: Profile, **kwargs) -> None:
    key = instance.blob_key
    if key:
        # Only once the deletion is committed: a rolled-back delete keeps its blob.
        transaction.on_commit(lambda: get_storage().delete(key))
