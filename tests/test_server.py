from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from music_assistant.controllers.metadata.constants import MUSICBRAINZ_LINK_TASK_ID
from music_assistant.controllers.music.media.genres import GENRE_SCAN_TASK_ID
from music_assistant.mass import MusicAssistant
from music_assistant_models.enums import EventType, MediaType
from music_assistant_models.errors import ActionUnavailable, InvalidDataError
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

from library_enrichment.coverage import MEDIA_TYPES, PAGE_SIZE, Counts, coverage, unmapped_tracks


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
    return provider


async def test_read_only_report(mass):
    await records(mass)
    with (
        patch.object(mass.metadata, "update_metadata") as refresh,
        patch.object(mass.metadata, "schedule_update_metadata") as enqueue,
        patch.object(mass.music.genres, "scan_mappings") as scan,
        patch.object(mass.tasks, "run_task") as run,
        patch.object(mass.http_session, "get") as get,
        patch.object(
            mass.tasks, "register_scheduled_task", wraps=mass.tasks.register_scheduled_task
        ) as register,
    ):
        provider = await setup(mass)
        assert await provider.get_config_entries() == ()
        mass.signal_event(EventType.MUSIC_SYNC_COMPLETED)
        await asyncio.sleep(0.05)
        db = mass.music.database
        with patch.object(db, "get_rows_from_query", wraps=db.get_rows_from_query) as query:
            response = await provider.handle_page_request(make_mocked_request("GET", "/"), "")
            assert query.await_count == 2
            assert all(c.args[0].lstrip().startswith("WITH") for c in query.await_args_list)
        assert response.status == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert "default-src 'none'" in response.headers["Content-Security-Policy"]
        assert "Test Artist — Test Track" in response.text
        assert "Track genre coverage · 0.0%" in response.text
        assert "Lookup only" not in response.text
        assert [(c.kind, c.total) for c in await coverage(db)] == [
            (kind, 1) for kind in MEDIA_TYPES
        ]
        refresh.assert_not_called()
        enqueue.assert_not_called()
        scan.assert_not_called()
        get.assert_not_called()
        assert sorted(c.args[0] for c in run.call_args_list) == sorted(
            [GENRE_SCAN_TASK_ID, MUSICBRAINZ_LINK_TASK_ID]
        )
        assert not any(
            c.kwargs.get("task_id", "").startswith("enrich_") for c in register.call_args_list
        )
        with pytest.raises(InvalidDataError):
            mass.tasks.get_task(f"enrich_{provider.instance_id}")


async def test_album_only_then_direct(mass):
    _, album, track = await records(mass)
    provider = await setup(mass)
    genres = mass.music.genres
    await genres.restore_default_genres(content_type="music")
    ids = {
        g.name.casefold(): g.item_id
        for g in await genres.library_items(hide_empty=False, content_type="music", summary=False)
    }
    await genres.add_media_mapping(ids["rock"], MediaType.ALBUM, album.item_id)
    await genres.exclude_genre_from_media_item(ids["jazz"], MediaType.TRACK, track.item_id)
    assert (await coverage(mass.music.database))[0] == Counts("track", 1, 0, 1)
    [(song, genre, status)] = await unmapped_tracks(mass.music.database, 1)
    assert (song, genre.casefold(), status) == (
        "Test Artist — Test Track",
        "rock",
        "Exclusions set",
    )
    assert not await genres.has_genre_mappings(MediaType.TRACK, track.item_id)
    await genres.add_media_mapping(ids["rock"], MediaType.TRACK, track.item_id)
    assert (await coverage(mass.music.database))[0] == Counts("track", 1, 1, 0)
    page = await provider.handle_page_request(make_mocked_request("GET", "/"), "/")
    assert "Track genre coverage · 100.0%" in page.text
    assert "Every library track has a genre mapping." in page.text
    assert await unmapped_tracks(mass.music.database, 1) == []


async def test_empty_and_invalid_requests(mass):
    provider = await setup(mass)
    response = await provider.handle_page_request(make_mocked_request("GET", "/"), "")
    assert "No library tracks yet." in response.text
    for page in ("0", "-1", "bad", "123456789", "1%20OR%201"):
        with pytest.raises(web.HTTPBadRequest):
            await provider.handle_page_request(make_mocked_request("GET", f"/?page={page}"), "")
    with pytest.raises(web.HTTPNotFound):
        await provider.handle_page_request(make_mocked_request("POST", "/"), "")
    with pytest.raises(web.HTTPNotFound):
        await provider.handle_page_request(make_mocked_request("GET", "/x"), "x")
    for action in ("run_batch", "refresh_all", "retry_review"):
        with pytest.raises(ActionUnavailable):
            await provider.handle_config_action(action)


async def test_multiple_sources_pagination_and_escaping(mass):
    provider = await setup(mass)
    artist, album, _ = await records(mass)
    for n in range(PAGE_SIZE):
        await mass.music.tracks.add_item_to_library(
            Track(
                item_id="0",
                provider="library",
                name=f"<script>Track {n}</script>",
                version="A & B",
                artists=UniqueList([artist]),
                album=album,
                provider_mappings=source(str(n), "filesystem_local") | source(str(n), "spotify"),
            )
        )
    first = await provider.handle_page_request(make_mocked_request("GET", "/"), "")
    last = await provider.handle_page_request(make_mocked_request("GET", "/?page=999"), "")
    assert first.text.count("&lt;script&gt;") == PAGE_SIZE
    assert "A &amp; B" in first.text and "<script>" not in first.text
    assert "?page=2" in first.text and "?page=1" in last.text
    assert "Test Track" not in first.text and "Test Track" in last.text
    assert (await coverage(mass.music.database))[0].total == PAGE_SIZE + 1
