from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver

from warden.api import SSO_ONLY_SESSION_KEY

# Set on the request by the SAML login so the receiver below keeps the session scoped.
SAML_LOGIN_ATTR = "_warden_saml_login"


@receiver(user_logged_in, dispatch_uid="access.full_session_on_login")
def unscope_session_on_login(sender, request, user, **kwargs):
    """A Google (or dev) login proves the email address: the session is no longer SSO-only."""
    if request is None or getattr(request, SAML_LOGIN_ATTR, False):
        return
    session = getattr(request, "session", None)
    if session is not None:
        session.pop(SSO_ONLY_SESSION_KEY, None)
