from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import aiosqlite
from aiohttp import web
from music_assistant.controllers.metadata.constants import CONF_ENABLE_ONLINE_METADATA
from music_assistant.models.plugin import PluginProvider
from music_assistant_models.background_task import TaskSchedule
from music_assistant_models.config_entries import ConfigActionResult, ConfigEntry
from music_assistant_models.enums import ConfigEntryType, EventType
from music_assistant_models.errors import InvalidDataError

from .engine import Engine
from .lastfm import LastFM
from .queue import Queue
from .report import dashboard

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.event import MassEvent
    from music_assistant_models.provider import ProviderManifest


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> PluginProvider:
    return LibraryEnrichment(mass, manifest, config)


class LibraryEnrichment(PluginProvider):
    """Refresh metadata across the household library."""

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        return (
            ConfigEntry(key="after_sync", type=ConfigEntryType.BOOLEAN, default_value=True),
            ConfigEntry(
                key="batch_size", type=ConfigEntryType.INTEGER, default_value=100, range=(1, 500)
            ),
            ConfigEntry(
                key="force_missing",
                type=ConfigEntryType.BOOLEAN,
                default_value=False,
                advanced=True,
            ),
            ConfigEntry(key="lastfm_key", type=ConfigEntryType.SECURE_STRING, required=False),
            ConfigEntry(key="apply_matches", type=ConfigEntryType.BOOLEAN, default_value=False),
            ConfigEntry(
                key="run_batch", type=ConfigEntryType.ACTION, action="run_batch", required=False
            ),
            ConfigEntry(
                key="refresh_all",
                type=ConfigEntryType.ACTION,
                action="refresh_all",
                required=False,
                advanced=True,
                destructive=True,
            ),
            ConfigEntry(
                key="retry_review",
                type=ConfigEntryType.ACTION,
                action="retry_review",
                required=False,
            ),
        )

    async def handle_async_init(self) -> None:
        self.folder = Path(self.mass.storage_path) / self.domain
        await asyncio.to_thread(self.folder.mkdir, parents=True, exist_ok=True)
        self.path = self.folder / "queue.sqlite3"
        self.task_id = f"enrich_{self.instance_id}"
        self.timer_id = f"{self.task_id}_next"
        self.discovery = True
        self.lock = asyncio.Lock()
        self.stopped = False
        self.retry = False
        self.client = None
        key = self.get_config_value("lastfm_key")
        if isinstance(key, str) and key.strip():
            self.client = LastFM(self.mass.http_session, key.strip())
        async with aiosqlite.connect(self.path) as db:
            await Queue(db).initialize()

    async def loaded_in_mass(self) -> None:
        self.unsubscribe = self.mass.subscribe(self.on_sync, EventType.MUSIC_SYNC_COMPLETED)
        self.mass.tasks.register_scheduled_task(
            task_id=self.task_id,
            name="Enrich library metadata",
            handler=self.run,
            schedule=TaskSchedule.hourly(),
            initial_delay=60,
            allow_retry=True,
        )

    def on_sync(self, event: MassEvent) -> None:
        if self.get_config_value("after_sync", True):
            self.discovery = True
            self.schedule(25)

    def schedule(self, delay: int) -> None:
        if not self.stopped:
            self.mass.call_later(delay, self.resume, task_id=self.timer_id)

    def resume(self) -> None:
        if self.stopped:
            return
        task = self.mass.tasks.get_task(self.task_id)
        if task.schedule and not task.schedule.enabled:
            return
        if self.lock.locked():
            self.schedule(60)
        else:
            self.mass.tasks.run_task(self.task_id)

    async def handle_config_action(self, action: str) -> ConfigActionResult:
        if action not in {"run_batch", "retry_review", "refresh_all"}:
            raise InvalidDataError("Unknown action")
        self.discovery = True
        self.retry |= action == "retry_review"
        if action == "refresh_all":
            async with aiosqlite.connect(self.path) as db:
                await Queue(db).mark_full_refresh()
        if self.lock.locked():
            self.schedule(60)
        else:
            self.mass.tasks.run_task(self.task_id)
        return ConfigActionResult(
            message="Library check queued. See Background Tasks for progress."
        )

    async def run(self) -> None:
        if self.stopped or self.lock.locked():
            return
        async with self.lock:
            self.mass.cancel_timer(self.timer_id)
            discover = self.discovery
            self.discovery = False
            online = self.mass.metadata.config.get_value(CONF_ENABLE_ONLINE_METADATA)
            engine = Engine(
                self.mass,
                self.logger,
                self.client if online else None,
                apply_matches=bool(self.get_config_value("apply_matches")),
                force_missing=bool(self.get_config_value("force_missing")),
            )
            size = self.get_config_value("batch_size", 100)
            limit = max(1, min(500, size)) if isinstance(size, int) else 100
            try:
                async with aiosqlite.connect(self.path) as db:
                    queue = Queue(db)
                    if self.retry:
                        await queue.retry_review()
                        self.retry = False
                    delay = await engine.run(
                        queue, limit, discover, await queue.full_refresh_pending()
                    )
                if self.mass.music.active_sync_tasks:
                    self.discovery = True
                if self.discovery or self.retry:
                    self.schedule(60)
                elif delay is not None:
                    self.discovery = delay > 60
                    self.schedule(delay)
                else:
                    self.discovery = True
            except Exception, asyncio.CancelledError:
                self.discovery = True
                raise

    async def handle_page_request(self, request: web.Request, path: str) -> web.StreamResponse:
        if request.method != "GET" or path.strip("/"):
            raise web.HTTPNotFound()
        page = request.query.get("page", "1")
        if not page.isdecimal() or len(page) > 8:
            raise web.HTTPBadRequest()
        async with aiosqlite.connect(self.path) as db:
            html = await dashboard(
                db,
                self.lock.locked(),
                bool(
                    self.client and self.mass.metadata.config.get_value(CONF_ENABLE_ONLINE_METADATA)
                ),
                bool(self.get_config_value("apply_matches")),
                int(page),
            )
        return web.Response(
            text=html, content_type="text/html", headers={"Cache-Control": "no-store"}
        )

    async def unload(self, is_removed: bool = False) -> None:
        self.stopped = True
        if hasattr(self, "unsubscribe"):
            self.unsubscribe()
        if hasattr(self, "timer_id"):
            self.mass.cancel_timer(self.timer_id)
        if hasattr(self, "task_id"):
            await self.mass.tasks.unregister_scheduled_task_and_wait(
                self.task_id, clear_persisted_state=is_removed
            )
        if is_removed and hasattr(self, "path"):
            async with self.lock:
                await asyncio.to_thread(self.path.unlink, missing_ok=True)
