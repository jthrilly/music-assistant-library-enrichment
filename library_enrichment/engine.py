from __future__ import annotations

import asyncio
import math
import random
import time
from collections import Counter, deque
from typing import TYPE_CHECKING

from music_assistant.controllers.metadata.constants import REFRESH_INTERVAL
from music_assistant.controllers.tasks.context import (
    report_current_task_failure,
    set_current_task_report,
    update_current_task_progress_from_index,
    update_current_task_progress_text,
)
from music_assistant.helpers.throttle_retry import is_rate_limit_error
from music_assistant_models.enums import MediaType, ProviderFeature, SortDirection, SortField
from music_assistant_models.errors import (
    MediaNotFoundError,
    ResourceTemporarilyUnavailable,
    RetriesExhausted,
)
from music_assistant_models.media_items import Track

from .lastfm import LastFM, LookupFailed, Match, normal
from .queue import DAY, KINDS, Item, Queue, Result

if TYPE_CHECKING:
    import logging

    from music_assistant.mass import MusicAssistant
    from music_assistant_models.media_items import MediaItem


FEATURES = {
    MediaType.ARTIST: ProviderFeature.ARTIST_METADATA,
    MediaType.ALBUM: ProviderFeature.ALBUM_METADATA,
    MediaType.TRACK: ProviderFeature.TRACK_METADATA,
}


def native_wait(error: Exception) -> int:
    # MA wraps long Retry-After responses in RetriesExhausted with the original cause.
    cause = error.__cause__ if isinstance(error, RetriesExhausted) else error
    if isinstance(cause, ResourceTemporarilyUnavailable):
        return max(0, min(DAY, math.ceil(cause.backoff_time)))
    if isinstance(error, RetriesExhausted) and error.translation_args:
        unit = {"rate_limited_minutes": 60, "rate_limited_hours": 3600}.get(
            error.translation_key or ""
        )
        value = error.translation_args[0]
        if unit and isinstance(value, int):
            return min(DAY, max(0, value * unit))
    return 0


class Engine:
    def __init__(
        self,
        mass: MusicAssistant,
        logger: logging.Logger,
        client: LastFM | None,
        *,
        apply_matches: bool,
        force_missing: bool,
    ) -> None:
        self.mass = mass
        self.logger = logger
        self.client = client
        self.apply_matches = apply_matches
        self.force_missing = force_missing

    async def inventory(self) -> list[Item]:
        groups: list[deque[Item]] = []
        for kind in KINDS:
            update_current_task_progress_text(f"Finding library items · {kind.value}")
            controller = self.mass.music.get_controller(kind)
            group: deque[Item] = deque()
            async for media in controller.iter_library_items(
                sort_field=SortField.TIMESTAMP_ADDED,
                sort_direction=SortDirection.DESC,
                library_items_only=True,
            ):
                if item := Item.from_media(media):
                    group.append(item)
            groups.append(group)
        result: list[Item] = []
        while any(groups):
            result.extend(group.popleft() for group in groups if group)
        return result

    async def read(self, item: Item) -> MediaItem:
        media = await self.mass.music.get_controller(item.kind).get_library_item(item.key)
        if not item.matches(media):
            raise MediaNotFoundError("Library identity changed")
        return media

    async def protected(self, track: Track) -> str:
        genres = self.mass.music.genres
        if await genres.has_genre_mappings(MediaType.TRACK, track.item_id):
            return "Already linked"
        if await genres.get_genre_exclusions_for_media_item(MediaType.TRACK, track.item_id):
            return "Track exclusion"
        if track.metadata.genres:
            return "Native tags"
        return ""

    async def active_genre(self, name: str) -> str | None:
        genres = self.mass.music.genres
        offset = 0
        ids: set[str] = set()
        while True:
            page = await genres.library_items(
                hide_empty=False, content_type="music", summary=False, limit=200, offset=offset
            )
            ids.update(str(g.item_id) for g in page if normal(g.name) == normal(name))
            if len(page) < 200:
                break
            offset += len(page)
        if len(ids) != 1:
            return None
        key = ids.pop()
        banned = await genres.get_global_genre_exclusions()
        return None if any(str(g.get("item_id")) == key for g in banned) else key

    async def link(self, queue: Queue, item: Item, track: Track, match: Match, due: int) -> Result:
        if not match.genre:
            return Result("review", match.reason, min(due, int(time.time()) + 30 * DAY))
        key = await self.active_genre(match.genre)
        if not key:
            return Result("review", f"{match.genre} is unavailable or excluded", due)
        note = f"{match.genre} · {match.reason}"
        if not self.apply_matches:
            return Result("suggested", note, due)
        fresh = await self.read(item)
        if not isinstance(fresh, Track) or (
            fresh.name,
            fresh.version,
            fresh.artist_str,
            fresh.mbid,
            fresh.album,
        ) != (track.name, track.version, track.artist_str, track.mbid, track.album):
            return Result("review", "Recording changed during lookup", int(time.time()) + DAY)
        if reason := await self.protected(fresh):
            return Result("checked", reason, due, reason == "Native tags")
        if self.mass.music.active_sync_tasks:
            return Result("retry", "Sync began during lookup", int(time.time()) + 300)
        genres = self.mass.music.genres
        await genres.add_media_mapping(genre_id=key, media_type=MediaType.TRACK, media_id=item.key)
        actual = await genres.get_genres_for_media_item(MediaType.TRACK, item.key)
        if not any(str(g.item_id) == key for g in actual):
            raise RuntimeError("Genre verification failed")
        await queue.record_link(item, key, match.genre, match.reason)
        return Result("linked", note, due)

    async def process(self, queue: Queue, item: Item) -> Result:
        now = int(time.time())
        media = await self.read(item)
        stamp = media.metadata.last_refresh or 0
        old_tags = set(media.metadata.genres or ())
        stale = now - stamp >= REFRESH_INTERVAL
        force = item.force or bool(
            self.force_missing
            and not stale
            and not item.attempts
            and isinstance(media, Track)
            and not old_tags
            and not await self.protected(media)
        )
        if stale or force:
            uri = media.uri
            if not uri or uri != f"library://{item.kind.value}/{item.key}":
                raise MediaNotFoundError("Unexpected library URI")
            if (feature := FEATURES.get(item.kind)) and any(
                provider.rate_limited
                for provider in self.mass.metadata.providers
                if feature in provider.supported_features
            ):
                raise ProviderCoolingDown(item.kind.value, now + 300)
            if (until := await queue.paused_until("native")) > now:
                raise ProviderCoolingDown(item.kind.value, until)
            if await self.mass.metadata.update_metadata(uri, force_refresh=force) is None:
                raise MediaNotFoundError("Item removed during update")
            if item.force:
                await queue.refreshed(item)
            media = await self.read(item)
            stamp = media.metadata.last_refresh or 0
        due = max(now + DAY, int(stamp + REFRESH_INTERVAL + 1))
        scan = bool(media.metadata.genres and set(media.metadata.genres) != old_tags)
        note = "Refreshed" if stale or force else "Recent metadata"
        if not isinstance(media, Track):
            return Result("checked", note, due, scan)
        if reason := await self.protected(media):
            return Result("checked", f"{note} · {reason}", due, scan or reason == "Native tags")
        if not self.client:
            return Result("review", "No track genre · Last.fm off", due)
        if (until := await queue.paused_until("lastfm")) > time.time():
            return Result("waiting", "Last.fm cooldown", until)
        match = await self.client.lookup(media)
        return await self.link(queue, item, media, match, due)

    async def run(
        self, queue: Queue, limit: int, discover: bool, refresh_all: bool = False
    ) -> int | None:
        """Return seconds until the next continuation, or None for the normal schedule."""
        if self.mass.music.active_sync_tasks:
            update_current_task_progress_text("Waiting for library sync")
            return 60
        if discover or refresh_all:
            inventory = await self.inventory()
            if self.mass.music.active_sync_tasks:
                return 60
            await queue.reconcile(inventory)
            if refresh_all:
                await queue.request_refresh()
        await queue.set_mode(
            ("apply" if self.apply_matches else "suggest") if self.client else "off"
        )
        rows = await queue.batch(limit)
        states: Counter[str] = Counter()
        paused: set[MediaType] = set()
        deadline = time.monotonic() + 600
        for n, item in enumerate(rows):
            if self.mass.music.active_sync_tasks or time.monotonic() >= deadline:
                break
            if item.kind in paused:
                continue
            update_current_task_progress_from_index(
                n, len(rows), f"Checking {item.kind.value} · {n + 1}/{len(rows)}"
            )
            try:
                async with asyncio.timeout(360):
                    outcome = await self.process(queue, item)
            except ProviderCoolingDown as pause:
                await queue.pause(pause.scope, pause.until)
                paused.add(item.kind)
                states[f"{item.kind.value} cooldown"] += 1
                continue
            except MediaNotFoundError:
                outcome = Result("missing", "No longer in library", int(time.time()) + DAY)
            except Exception as err:
                reason = str(err) if isinstance(err, LookupFailed) else type(err).__name__
                self.logger.warning(
                    "Enrichment deferred for %s/%s (%s)", item.kind, item.key, reason
                )
                report_current_task_failure(f"{item.kind.value} {item.key} · {reason}")
                now = math.ceil(time.time())
                delay = min(DAY, 900 * (2 ** min(item.attempts, 7)) + random.randint(0, 120))
                if isinstance(err, LookupFailed):
                    await queue.pause("lastfm", now + err.delay)
                    delay = max(delay, err.delay)
                elif isinstance(
                    err, (TimeoutError, RetriesExhausted, ResourceTemporarilyUnavailable)
                ):
                    wait = native_wait(err)
                    if is_rate_limit_error(err) or wait:
                        await queue.pause("native", now + max(300, wait))
                    await queue.pause(item.kind.value, now + max(900, wait))
                    paused.add(item.kind)
                    delay = max(delay, wait)
                outcome = Result("retry", reason, now + delay)
            await queue.finish(item, outcome)
            states[outcome.state] += 1
        # The native scanner shares the task scheduler. Waiting for it here can block the queue.
        if await queue.scan_due() and not self.mass.music.active_sync_tasks:
            status = await self.mass.music.genres.scan_mappings()
            if status["status"] == "triggered":
                await queue.scan_queued()
        summary = ", ".join(f"{n} {k}" for k, n in states.items()) or "No items due"
        update_current_task_progress_text(summary)
        set_current_task_report(summary)
        return 60 if await queue.scan_due() else await queue.next_delay()


class ProviderCoolingDown(Exception):
    def __init__(self, scope: str, until: int) -> None:
        super().__init__(scope)
        self.scope = scope
        self.until = until
