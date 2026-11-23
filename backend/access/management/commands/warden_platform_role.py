"""Grant, revoke or list platform roles (Pattern's access to every organization).

    manage.py warden_platform_role grant <email> admin|supervisor|manager
    manage.py warden_platform_role revoke <email>
    manage.py warden_platform_role list

The user must have signed in once (or is created). Every change is written to the platform audit log.
"""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.db import transaction

from access import audit
from access.models import PlatformRole, PlatformRoleName
from accounts.models import User


class Command(BaseCommand):
    help = "Otorga, retira o lista los roles de plataforma (acceso de Pattern a todas las organizaciones)."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["grant", "revoke", "list"])
        parser.add_argument("email", nargs="?")
        parser.add_argument("role", nargs="?", choices=PlatformRoleName.values)

    def handle(self, *args, action, email=None, role=None, **options):
        if action == "list":
            rows = PlatformRole.objects.select_related("user").order_by("role", "user__email")
            if not rows:
                self.stdout.write("Nadie tiene un rol de plataforma.")
            for row in rows:
                self.stdout.write(f"{row.user.email}\t{row.role}\t{row.granted_at:%Y-%m-%d %H:%M}")
            return
        if not email:
            raise CommandError("Indica el correo.")
        email = email.strip().lower()
        try:
            validate_email(email)
        except ValidationError:
            raise CommandError(f"«{email}» no es un correo válido.") from None
        actor_label = "manage.py warden_platform_role"
        with transaction.atomic():
            if action == "grant":
                if not role:
                    raise CommandError("Indica el rol: admin, supervisor o manager.")
                user, _ = User.objects.get_or_create(email=email)
                previous = PlatformRole.objects.filter(user=user).values_list("role", flat=True).first()
                PlatformRole.objects.update_or_create(user=user, defaults={"role": role, "granted_by": actor_label})
                data = {"email": email, "role": role, "previous": previous}
                audit.log(None, None, "platform.role_grant", target=("user", user.pk, email), data=data, actor=None)
                self.stdout.write(self.style.SUCCESS(f"{email} ahora es {PlatformRoleName(role).label}."))
                return
            user = User.objects.filter(email=email).first()
            deleted = PlatformRole.objects.filter(user=user).delete()[0] if user else 0
            if not deleted:
                raise CommandError(f"{email} no tiene un rol de plataforma.")
            audit.log(
                None, None, "platform.role_revoke", target=("user", user.pk, email), data={"email": email}, actor=None
            )
            self.stdout.write(self.style.SUCCESS(f"{email} ya no tiene rol de plataforma."))
