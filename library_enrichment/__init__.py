from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web
from music_assistant.models.metadata_provider import MetadataProvider
from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType, EventType, ProviderFeature, ProviderType
from music_assistant_models.media_items import Track

from .local import agreement, apply_matches, protected
from .offline import INDEX_NAME, keys_for, lookup, missing_fields
from .report import dashboard

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant.mass import MusicAssistant
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.event import MassEvent
    from music_assistant_models.media_items import Album, Artist, MediaItemMetadata
    from music_assistant_models.provider import ProviderManifest


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> MetadataProvider:
    return LibraryEnrichment(
        mass,
        manifest,
        config,
        {
            ProviderFeature.TRACK_METADATA,
            ProviderFeature.ARTIST_METADATA,
            ProviderFeature.ALBUM_METADATA,
        },
    )


class LibraryEnrichment(MetadataProvider):
    """Supply missing music metadata using only local evidence."""

    _unsubscribe: Callable[[], None] | None = None
    _worker: asyncio.Task[None] | None = None
    _pending = False
    _status = "Automatic local updates are off."

    @property
    def is_local(self) -> bool:
        return True

    @property
    def index(self) -> Path:
        if self.get_config_value("use_media_index", False):
            return Path("/media") / INDEX_NAME
        return Path(self.mass.storage_path) / INDEX_NAME

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        return tuple(
            ConfigEntry(key=key, type=ConfigEntryType.BOOLEAN, required=False, default_value=False)
            for key in ("apply_local_matches", "infer_genres", "use_media_index")
        )

    async def loaded_in_mass(self) -> None:
        if self.config.type == ProviderType.PLUGIN:
            self.mass.config.set_raw_provider_config_value(
                self.instance_id, "type", ProviderType.METADATA.value
            )
            self.config.type = ProviderType.METADATA
        if self.get_config_value("apply_local_matches", False):
            self._unsubscribe = self.mass.subscribe(self._schedule, EventType.MUSIC_SYNC_COMPLETED)
            self._schedule()

    async def unload(self, is_removed: bool = False) -> None:
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        if self._worker:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)

    async def get_artist_metadata(self, artist: Artist) -> MediaItemMetadata | None:
        return await self._metadata(artist)

    async def get_album_metadata(self, album: Album) -> MediaItemMetadata | None:
        return await self._metadata(album)

    async def get_track_metadata(self, track: Track) -> MediaItemMetadata | None:
        return await self._metadata(track)

    async def _metadata(self, item: Artist | Album | Track) -> MediaItemMetadata | None:
        if item.provider != "library" or not item.item_id.isdecimal():
            return None
        try:
            matches = await asyncio.to_thread(lookup, self.index, keys_for(item))
        except (sqlite3.Error, OSError, ValueError) as err:
            self.logger.warning("Cannot read the offline index: %s", err)
            return None
        result = missing_fields(item, matches)
        if (
            not item.metadata.genres
            and not (result and result.genres)
            and isinstance(item, Track)
            and self.get_config_value("infer_genres", False)
        ):
            item_id = int(item.item_id)
            genres = await agreement(self.mass.music.database, [item_id])
            result = missing_fields(item, matches, genres.get(item_id))
        if result and result.genres and await protected(self.mass, item.media_type, item.item_id):
            result.genres = None
            if not result.label and not result.release_date:
                return None
        return result

    def _schedule(self, event: MassEvent | None = None) -> None:
        self._pending = True
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while self._pending:
            self._pending = False
            self._status = "Applying local matches."
            try:
                count = await apply_matches(
                    self.mass, self.index, self.get_config_value("infer_genres", False)
                )
                self._status = f"Last local pass updated {count:,} items."
            except Exception:
                self._status = "Local update failed. Check the server log and index."
                self.logger.exception("Local metadata update failed")

    async def handle_page_request(self, request: web.Request, path: str) -> web.StreamResponse:
        if request.method != "GET" or path.strip("/"):
            raise web.HTTPNotFound()
        page = request.query.get("page", "1")
        if not page.isdecimal() or len(page) > 8 or int(page) < 1:
            raise web.HTTPBadRequest()
        return web.Response(
            text=await dashboard(
                self.mass.music.database,
                int(page),
                self._status,
                await asyncio.to_thread(self.index.is_file),
            ),
            content_type="text/html",
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
                "Referrer-Policy": "no-referrer",
            },
        )
