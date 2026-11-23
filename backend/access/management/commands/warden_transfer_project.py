"""Move a project to another organization (the same as the console's "Transferir", for the server).

    manage.py warden_transfer_project <org> <project> <target_org> [--slug nuevo] [--dry-run] [--actor correo]

`--dry-run` only prints what would change. `--actor` is the Pattern admin written in the audit log (optional).
"""

import json

from django.core.management.base import BaseCommand, CommandError

from access import transfer
from access.platform import is_platform_admin
from accounts.models import User
from orgs.models import Organization, Project


class Command(BaseCommand):
    help = "Transfiere un proyecto (con todos sus datos y su DSN) a otra organización."

    def add_arguments(self, parser):
        parser.add_argument("org")
        parser.add_argument("project")
        parser.add_argument("target_org")
        parser.add_argument("--slug", default=None, help="Nuevo identificador en la organización de destino.")
        parser.add_argument("--dry-run", action="store_true", help="Solo muestra lo que cambiaría.")
        parser.add_argument("--actor", default=None, help="Correo del Pattern Admin que figura en la auditoría.")

    def handle(self, *args, org, project, target_org, slug=None, dry_run=False, actor=None, **options):
        project_obj = (
            Project.objects.select_related("organization").filter(organization__slug=org, slug=project).first()
        )
        if project_obj is None:
            raise CommandError(f"No existe el proyecto {org}/{project}.")
        target = Organization.objects.filter(slug=target_org).first()
        if target is None:
            raise CommandError(f"No existe la organización {target_org}.")
        actor_user = None
        if actor:
            actor_user = User.objects.filter(email__iexact=actor.strip()).first()
            if actor_user is None or not is_platform_admin(actor_user):
                raise CommandError(f"{actor} no es Pattern Admin.")
        try:
            if dry_run:
                result = transfer.preview(project_obj, target, slug)
            else:
                result = transfer.transfer(project_obj, target, slug, actor=actor_user)
        except transfer.TransferError as error:
            raise CommandError(error.message) from None
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
        if not dry_run:
            self.stdout.write(self.style.SUCCESS(f"Proyecto transferido a {target.slug}/{result['project']['slug']}."))
