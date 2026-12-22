"""Custom response renderers."""

from typing import Any

from rest_framework.renderers import BaseRenderer


class ZipRenderer(BaseRenderer):
    """Advertise ZIP responses during DRF content negotiation."""

    media_type = "application/zip"
    format = "zip"
    charset = None
    render_style = "binary"

    def render(
        self,
        data: Any,
        accepted_media_type: str | None = None,
        renderer_context: dict[str, Any] | None = None,
    ) -> bytes:
        """Return already-built archive bytes unchanged."""
        if data is None:
            return b""
        if isinstance(data, bytes):
            return data
        raise TypeError("ZIP responses must contain bytes.")
