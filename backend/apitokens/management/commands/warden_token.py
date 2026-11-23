"""Create an API token from the command line (CI bootstrap, scripts).

python manage.py warden_token --org pattern --name "CI"                 # organization auth token (org:ci)
python manage.py warden_token --user dev@pattern.pe --name cli --scopes org:read,project:releases
"""

from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from apitokens.models import DEFAULT_USER_SCOPES, ORG_TOKEN_SCOPES, USER_SCOPES, OrgAuthToken, UserApiToken
from apitokens.tokens import generate_org_token, generate_user_token, hash_token
from orgs.models import Organization


class Command(BaseCommand):
    help = "Crea un token de API (se muestra una sola vez)."

    def add_arguments(self, parser):
        parser.add_argument("--org", help="slug de la organización (token de organización)")
        parser.add_argument("--user", help="email del usuario (token personal)")
        parser.add_argument("--name", default="CLI")
        parser.add_argument("--scopes", default=",".join(DEFAULT_USER_SCOPES), help="solo tokens personales")

    def handle(self, *args, org=None, user=None, name="CLI", scopes="", **options):
        if bool(org) == bool(user):
            raise CommandError("Indica --org o --user (uno de los dos).")
        if org:
            organization = Organization.objects.filter(slug=org).first()
            if organization is None:
                raise CommandError(f"No existe la organización {org!r}.")
            raw = generate_org_token(organization.slug)
            OrgAuthToken.objects.create(
                organization=organization,
                name=name,
                scopes=list(ORG_TOKEN_SCOPES),
                token_hash=hash_token(raw),
                token_last_chars=raw[-4:],
            )
        else:
            account = User.objects.filter(email__iexact=user).first()
            if account is None:
                raise CommandError(f"No existe el usuario {user!r}.")
            wanted = [s.strip() for s in scopes.split(",") if s.strip()]
            invalid = [s for s in wanted if s not in USER_SCOPES]
            if invalid:
                raise CommandError(f"Scopes inválidos: {', '.join(invalid)}")
            raw = generate_user_token()
            UserApiToken.objects.create(
                user=account, name=name, scopes=wanted, token_hash=hash_token(raw), token_last_chars=raw[-4:]
            )
        self.stdout.write(raw)
