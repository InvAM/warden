"""WSGI entry point (gunicorn warden.wsgi:application)."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "warden.settings")

application = get_wsgi_application()
