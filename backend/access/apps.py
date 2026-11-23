from django.apps import AppConfig


class AccessConfig(AppConfig):
    name = "access"
    verbose_name = "Acceso: equipos, auditoría, SSO y SCIM"

    def ready(self):
        from warden.periodic import register_periodic

        from . import signals  # noqa: F401
        from .audit import purge_old_entries
        from .jobs import expire_memberships
        from .magic import purge_expired_links
        from .saml import purge_expired_nonces

        register_periodic("access.purge_audit_log", purge_old_entries, every_seconds=24 * 3600)
        register_periodic("access.purge_saml_nonces", purge_expired_nonces, every_seconds=600)
        register_periodic("access.expire_memberships", expire_memberships, every_seconds=300)
        register_periodic("access.purge_magic_links", purge_expired_links, every_seconds=3600)
