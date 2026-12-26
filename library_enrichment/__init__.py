from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web
from music_assistant.models.plugin import PluginProvider

from .report import dashboard

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> PluginProvider:
    return LibraryEnrichment(mass, manifest, config)


class LibraryEnrichment(PluginProvider):
    """Show genre coverage from Music Assistant's local library."""

    async def handle_page_request(self, request: web.Request, path: str) -> web.StreamResponse:
        if request.method != "GET" or path.strip("/"):
            raise web.HTTPNotFound()
        page = request.query.get("page", "1")
        if not page.isdecimal() or len(page) > 8 or int(page) < 1:
            raise web.HTTPBadRequest()
        return web.Response(
            text=await dashboard(self.mass.music.database, int(page)),
            content_type="text/html",
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
                "Referrer-Policy": "no-referrer",
            },
        )
