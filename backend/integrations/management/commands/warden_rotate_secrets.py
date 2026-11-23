"""Re-encrypt every stored integration credential with the current primary key.

Run after changing `WARDEN_ENCRYPTION_KEY` (with the old key in `WARDEN_ENCRYPTION_KEY_PREVIOUS`)."""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from integrations import crypto
from integrations.models import Integration


class Command(BaseCommand):
    help = "Re-encrypt integration credentials with the current WARDEN_ENCRYPTION_KEY."

    def handle(self, *args, **options):
        rotated = failed = 0
        with transaction.atomic():
            for integration in Integration.objects.select_for_update():
                try:
                    integration.secret_encrypted = crypto.rotate(integration.secret_encrypted)
                    integration.webhook_secret_encrypted = crypto.rotate(integration.webhook_secret_encrypted)
                except crypto.DecryptionError:
                    failed += 1
                    self.stderr.write(f"No se pudo descifrar la integración #{integration.pk} ({integration.name}).")
                    continue
                integration.save(update_fields=["secret_encrypted", "webhook_secret_encrypted"])
                rotated += 1
        self.stdout.write(f"{rotated} integración(es) re-cifradas, {failed} con error.")
        if failed:
            raise CommandError("Algunas credenciales no se pudieron descifrar: vuelve a conectarlas.")
