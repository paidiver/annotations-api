"""API application configuration module."""

from django.apps import AppConfig


class ApiConfig(AppConfig):
    """API application configuration class."""

    name = "api"

    def ready(self) -> None:
        """Import signal handlers."""
        import api.schema  # noqa: F401, PLC0415
