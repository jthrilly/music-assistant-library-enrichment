from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import aiosqlite
from aiohttp.test_utils import make_mocked_request
from music_assistant.mass import MusicAssistant
from music_assistant_models.enums import EventType, MediaType
from music_assistant_models.media_items import (
    Album,
    Artist,
    Audiobook,
    Playlist,
    Podcast,
    ProviderMapping,
    Track,
    UniqueList,
)

from library_enrichment.queue import KINDS


def source(name: str, domain: str = "spotify", present: bool = True) -> set[ProviderMapping]:
    return {
        ProviderMapping(
            item_id=name,
            provider_domain=domain,
            provider_instance=domain + "_1",
            in_library=present,
        )
    }


async def records(mass: MusicAssistant):
    artist = await mass.music.artists.add_item_to_library(
        Artist(
            item_id="0", provider="library", name="Test Artist", provider_mappings=source("artist")
        )
    )
    album = await mass.music.albums.add_item_to_library(
        Album(
            item_id="0",
            provider="library",
            name="Test Release",
            artists=UniqueList([artist]),
            provider_mappings=source("album"),
        )
    )
    track = await mass.music.tracks.add_item_to_library(
        Track(
            item_id="0",
            provider="library",
            name="Test Track",
            artists=UniqueList([artist]),
            album=album,
            provider_mappings=source("track", "qobuz"),
        )
    )
    await mass.music.playlists.add_item_to_library(
        Playlist(
            item_id="0",
            provider="library",
            name="My test playlist",
            provider_mappings=source("pl", "builtin"),
        )
    )
    await mass.music.audiobooks.add_item_to_library(
        Audiobook(
            item_id="0",
            provider="library",
            name="Book",
            provider_mappings=source("book", "audiobookshelf"),
        )
    )
    await mass.music.podcasts.add_item_to_library(
        Podcast(
            item_id="0",
            provider="library",
            name="Show",
            provider_mappings=source("show", "podcastfeed"),
        )
    )
    await mass.music.artists.add_item_to_library(
        Artist(
            item_id="0",
            provider="library",
            name="Lookup only",
            provider_mappings=source("external", present=False),
        )
    )
    return artist, album, track


async def setup(mass: MusicAssistant):
    result = await mass.config.setup_provider("library_enrichment")
    assert result.result
    provider = mass.get_provider(result.result["instance_id"])
    assert provider and provider.available
    for _ in range(100):
        if hasattr(provider, "unsubscribe"):
            break
        await asyncio.sleep(0.01)
    assert hasattr(provider, "unsubscribe")
    return provider


async def test_full_library_and_resume(mass: MusicAssistant) -> None:
    provider = await setup(mass)
    artist, album, track = await records(mass)
    assert mass.tasks.get_task(provider.task_id).schedule.enabled
    calls = []

    async def update(uri: str, force_refresh: bool = False):
        calls.append(uri)
        return await mass.music.get_item_by_uri(uri)

    with patch.object(mass.metadata, "update_metadata", side_effect=update):
        await provider.run()
        assert {u.split("/")[2] for u in calls} == {k.value for k in KINDS}
        assert len(calls) == 6
        await provider.run()
        assert len(calls) == 6
        new = await mass.music.tracks.add_item_to_library(
            Track(
                item_id="0",
                provider="library",
                name="Track two",
                artists=UniqueList([artist]),
                album=album,
                provider_mappings=source("another", "filesystem_local"),
            )
        )
        with patch.object(provider, "schedule") as schedule:
            mass.signal_event(EventType.MUSIC_SYNC_COMPLETED)
            await asyncio.sleep(0.05)
            schedule.assert_called_with(25)
        await provider.run()
        assert calls[-1] == new.uri and len(calls) == 7
    result = await provider.handle_page_request(make_mocked_request("GET", "/"), "")
    assert result.status == 200 and "Test Track" in result.text
    async with aiosqlite.connect(provider.path) as db:
        rows = await db.execute_fetchall("SELECT kind,state FROM items")
        assert len(rows) == 7 and ("track", "review") in rows
    assert not await mass.music.genres.has_genre_mappings(MediaType.TRACK, track.item_id)


async def test_real_genre_link_and_exclusion(mass: MusicAssistant) -> None:
    provider = await setup(mass)
    artist, album, track = await records(mass)
    genres = mass.music.genres
    await genres.restore_default_genres(content_type="music")
    rock = next(
        g
        for g in await genres.library_items(hide_empty=False, content_type="music", summary=False)
        if g.name.casefold() == "rock"
    )
    excluded = await mass.music.tracks.add_item_to_library(
        Track(
            item_id="0",
            provider="library",
            name="Excluded",
            artists=UniqueList([artist]),
            album=album,
            provider_mappings=source("protected"),
        )
    )
    await genres.exclude_genre_from_media_item(rock.item_id, MediaType.TRACK, excluded.item_id)
    provider.client = AsyncMock()
    provider.client.lookup.return_value.genre = "Rock"
    provider.client.lookup.return_value.reason = "Test evidence"
    provider_config = provider.get_config_value

    def option(key, *args, **kwargs):
        if key == "apply_matches":
            return True
        return provider_config(key, *args, **kwargs)

    with (
        patch.object(provider, "get_config_value", side_effect=option),
        patch.object(mass.metadata, "update_metadata", return_value=track),
        patch.object(mass.metadata.config, "get_value", return_value=True),
    ):
        await provider.run()
        assert provider.client.lookup.await_count == 1
        assert not await genres.has_genre_mappings(MediaType.TRACK, excluded.item_id)
        found = await genres.get_genres_for_media_item(MediaType.TRACK, track.item_id)
        assert [g.item_id for g in found] == [rock.item_id]
        await provider.run()
        assert provider.client.lookup.await_count == 1
    async with aiosqlite.connect(provider.path) as db:
        assert await db.execute_fetchall("SELECT genre FROM audit") == [("Rock",)]


async def test_managed_native_refresh(mass: MusicAssistant) -> None:
    from types import SimpleNamespace
    from unittest.mock import PropertyMock

    from music_assistant_models.enums import ProviderFeature, TaskStatus
    from music_assistant_models.media_items import MediaItemMetadata

    provider = await setup(mass)
    artist = await mass.music.artists.add_item_to_library(
        Artist(
            item_id="0",
            provider="library",
            name="Mock credit",
            provider_mappings=source("credit", present=False),
        )
    )
    track = await mass.music.tracks.add_item_to_library(
        Track(
            item_id="0",
            provider="library",
            name="A recording",
            artists=UniqueList([artist]),
            provider_mappings=source("recording", "qobuz"),
        )
    )
    source_metadata = SimpleNamespace(
        supported_features={ProviderFeature.TRACK_METADATA},
        rate_limited=False,
        is_local=False,
        name="Test metadata",
        get_track_metadata=AsyncMock(
            return_value=MediaItemMetadata(
                genres={"rock"}, mood="bright", description="A test description"
            )
        ),
    )
    with (
        patch.object(
            type(mass.metadata),
            "providers",
            new_callable=PropertyMock,
            return_value=[source_metadata],
        ),
        patch.object(mass.metadata, "_link_track_to_musicbrainz", return_value=False),
        patch.object(mass.metadata.config, "get_value", return_value=True),
    ):
        changed = asyncio.Event()
        unsubscribe = mass.subscribe(lambda event: changed.set(), EventType.TASKS_UPDATED)
        await provider.handle_config_action("run_batch")
        async with asyncio.timeout(15):
            while mass.tasks.get_task(provider.task_id).status in (
                TaskStatus.RUNNING,
                TaskStatus.PENDING,
            ):
                await changed.wait()
                changed.clear()
        task = mass.tasks.get_task(provider.task_id)
        assert task.status == TaskStatus.SUCCESS, (task.last_error, task.logs)
        found = await mass.music.tracks.get_library_item(track.item_id)
        assert found.metadata.last_refresh
        assert found.metadata.mood == "bright"
        assert "rock" in found.metadata.genres
        async with asyncio.timeout(15):
            while (await mass.music.genres.get_scanner_status())["running"]:
                await changed.wait()
                changed.clear()
        assert await mass.music.genres.has_genre_mappings(MediaType.TRACK, track.item_id)
        unsubscribe()
        source_metadata.get_track_metadata.assert_awaited_once()


async def test_force_all_and_batch_limit(mass: MusicAssistant) -> None:
    provider = await setup(mass)
    _, _, track = await records(mass)
    provider_config = provider.get_config_value

    def option(key, *args, **kwargs):
        if key == "batch_size":
            return 2
        return provider_config(key, *args, **kwargs)

    with (
        patch.object(provider, "get_config_value", side_effect=option),
        patch.object(mass.metadata, "update_metadata", return_value=track) as update,
        patch.object(provider, "schedule") as schedule,
        patch.object(mass.tasks, "run_task"),
    ):
        await provider.handle_config_action("refresh_all")
        await provider.run()
        assert update.await_count == 2
        schedule.assert_called_with(60)
        await provider.run()
        await provider.run()
        assert update.await_count == 6
        assert all(c.kwargs["force_refresh"] for c in update.await_args_list)
        await provider.run()
        assert update.await_count == 6


async def test_suggestions_and_concurrent_manual_changes(mass: MusicAssistant) -> None:
    from library_enrichment.engine import Engine
    from library_enrichment.lastfm import Match
    from library_enrichment.queue import Item, Queue

    provider = await setup(mass)
    _, _, track = await records(mass)
    genres = mass.music.genres
    await genres.restore_default_genres(content_type="music")
    async with aiosqlite.connect(provider.path) as db:
        q = Queue(db)
        engine = Engine(mass, provider.logger, None, apply_matches=False, force_missing=False)
        item = Item.from_media(track)
        rock = await engine.active_genre("Rock")
        jazz = await engine.active_genre("Jazz")
        assert rock and jazz and item
        outcome = await engine.link(q, item, track, Match("Rock", "test"), 123)
        assert outcome.state == "suggested"
        assert not await genres.has_genre_mappings(MediaType.TRACK, track.item_id)
        engine.apply_matches = True
        await genres.add_media_mapping(jazz, MediaType.TRACK, track.item_id)
        await engine.link(q, item, track, Match("Rock", "test"), 123)
        assert [
            str(g.item_id)
            for g in await genres.get_genres_for_media_item(MediaType.TRACK, track.item_id)
        ] == [jazz]
        with patch.object(genres, "get_global_genre_exclusions", return_value=[{"item_id": rock}]):
            assert await engine.active_genre("Rock") is None


async def test_config_reload_checkpoint_and_removal(mass: MusicAssistant) -> None:
    provider = await setup(mass)
    assert provider.client is None
    assert provider.get_config_value("apply_matches") is False
    await records(mass)
    with patch.object(mass.metadata, "update_metadata", return_value=True):
        await provider.run()
    config = await mass.config.save_provider_config(
        provider.domain,
        {"lastfm_key": "test-only-secret", "batch_size": 3, "after_sync": False},
        instance_id=provider.instance_id,
    )
    assert (
        mass.config.get_raw_provider_config_value(provider.instance_id, "lastfm_key")
        != "test-only-secret"
    )
    await mass.load_provider_config(config)
    loaded = mass.get_provider(provider.instance_id)
    assert loaded and loaded is not provider and loaded.client.key == "test-only-secret"
    assert loaded.get_config_value("batch_size") == 3
    async with aiosqlite.connect(loaded.path) as db:
        assert await db.execute_fetchall("SELECT count(*) FROM items WHERE checked>0") == [(6,)]
    assert b"test-only-secret" not in await asyncio.to_thread(loaded.path.read_bytes)
    await mass.config.remove_provider_config(loaded.instance_id)
    assert not await asyncio.to_thread(loaded.path.exists)


async def test_rate_limit_holds_back_scheduled_refresh_after_reload(mass: MusicAssistant):
    from music_assistant_models.errors import RateLimited

    provider = await setup(mass)
    await records(mass)
    with (
        patch.object(
            mass.metadata, "update_metadata", side_effect=RateLimited("test", backoff_time=2400)
        ) as update,
        patch.object(provider, "schedule") as schedule,
    ):
        await provider.run()
        update.assert_awaited_once()
        assert schedule.call_args.args[0] >= 2399
    config = await mass.config.save_provider_config(
        provider.domain, {"batch_size": 25}, instance_id=provider.instance_id
    )
    await mass.load_provider_config(config)
    reloaded = mass.get_provider(provider.instance_id)
    assert reloaded and reloaded is not provider
    with (
        patch.object(mass.metadata, "update_metadata") as update,
        patch.object(reloaded, "schedule") as schedule,
    ):
        await reloaded.run()
        update.assert_not_called()
        assert schedule.call_args.args[0] >= 2390
        async with aiosqlite.connect(reloaded.path) as db:
            assert await db.execute_fetchall("SELECT count(*),sum(attempts) FROM items") == [(6, 1)]
