"""Config for testing."""

import os

from django.conf import settings

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

settings.ALLOWED_HOSTS = ["django", "localhost", "testserver"]
