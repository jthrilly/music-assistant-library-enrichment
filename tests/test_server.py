from __future__ import annotations

import asyncio
import json
from unittest.mock import PropertyMock, patch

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
from library_enrichment.local import apply_matches
from tools.build_index import build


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
        assert all(entry.default_value is False for entry in await provider.get_config_entries())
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


async def test_native_metadata_and_local_index(mass, tmp_path):

    provider = await setup(mass)
    assert provider.is_local and provider in mass.metadata.providers
    artist, album, track = await records(mass)
    artist.mbid = "66666666-1111-4111-8111-111111111111"
    album.mbid = "66666666-2222-4222-8222-222222222222"
    track.mbid = "66666666-3333-4333-8333-333333333333"
    for item in (artist, album, track):
        await mass.music.get_controller(item.media_type).update_item_in_library(item.item_id, item)
    artist_data = tmp_path / "artists.jsonl"
    artist_data.write_text(json.dumps({"id": artist.mbid, "genres": [{"name": "jazz"}]}))
    releases = tmp_path / "releases.jsonl"
    releases.write_text(
        json.dumps(
            {
                "id": album.mbid,
                "genres": [{"name": "rock"}],
                "date": "2001-02-03",
                "label-info": [{"label": {"name": "Test label"}}],
                "media": [
                    {
                        "tracks": [
                            {
                                "recording": {
                                    "id": track.mbid,
                                    "genres": [{"name": "ambient"}],
                                    "tags": [{"name": "personal"}],
                                }
                            }
                        ]
                    }
                ],
            }
        )
    )
    await asyncio.to_thread(build, provider.index, [("release", releases), ("artist", artist_data)])
    with (
        patch.object(mass.metadata, "update_metadata") as refresh,
        patch.object(mass.metadata, "schedule_update_metadata") as enqueue,
        patch.object(mass.http_session, "get") as get,
    ):
        assert (await provider.get_artist_metadata(artist)).genres == {"jazz"}
        assert (await provider.get_album_metadata(album)).label == "Test label"
        assert (await provider.get_track_metadata(track)).genres == {"ambient"}
        assert await apply_matches(mass, provider.index, True) == 3
        assert await apply_matches(mass, provider.index, True) == 0
        assert await provider.get_track_metadata(track) is None
        stored = await mass.music.tracks.get_library_item(track.item_id)
        assert stored.metadata.genres == {"ambient"}
        assert stored.metadata.last_refresh == track.metadata.last_refresh
        stored_album = await mass.music.albums.get_library_item(album.item_id)
        assert stored_album.metadata.release_date.date().isoformat() == "2001-02-03"
        assert stored_album.metadata.label == "Test label"
        assert stored_album.metadata.genres == {"rock"}
        assert (await coverage(mass.music.database))[0] == Counts("track", 1, 1, 0)
        refresh.assert_not_called()
        enqueue.assert_not_called()
        get.assert_not_called()


async def test_sync_inference_is_opt_in_and_respects_exclusions(mass):

    provider = await setup(mass)
    artist, album, track = await records(mass)
    genres = mass.music.genres
    await genres.sync_media_item_genres(MediaType.ALBUM, album.item_id, {"rock", "jazz"})
    assert await apply_matches(mass, provider.index, True) == 0
    await genres.sync_media_item_genres(MediaType.ARTIST, artist.item_id, {"rock"})
    assert await provider.get_track_metadata(track) is None
    assert await apply_matches(mass, provider.index, False) == 0
    rock = (await genres.get_genres_for_media_item(MediaType.ARTIST, artist.item_id))[0]
    await genres.exclude_genre_from_media_item(rock.item_id, MediaType.TRACK, track.item_id)
    assert await apply_matches(mass, provider.index, True) == 0
    assert not (await mass.music.tracks.get_library_item(track.item_id)).metadata.genres
    await genres.remove_genre_exclusion(rock.item_id, MediaType.TRACK, track.item_id)
    mass.config.set_raw_provider_config_value(provider.instance_id, "infer_genres", True)
    assert (await provider.get_track_metadata(track)).genres == {rock.name}
    mass.config.set_raw_provider_config_value(provider.instance_id, "apply_local_matches", True)
    await provider.loaded_in_mass()
    await provider._worker
    assert (await mass.music.tracks.get_library_item(track.item_id)).metadata.genres == {rock.name}
    added = await mass.music.tracks.add_item_to_library(
        Track(
            item_id="0",
            provider="library",
            name="Later",
            artists=UniqueList([artist]),
            album=album,
            provider_mappings=source("later"),
        )
    )
    old = provider._worker
    with (
        patch.object(mass.tasks, "run_task"),
        patch.object(mass.metadata, "update_metadata") as refresh,
    ):
        seen = asyncio.Event()
        unsubscribe = mass.subscribe(lambda event: seen.set(), EventType.MUSIC_SYNC_COMPLETED)
        mass.signal_event(EventType.MUSIC_SYNC_COMPLETED)
        await asyncio.wait_for(seen.wait(), timeout=5)
        unsubscribe()
        assert old is not provider._worker
        await provider._worker
        refresh.assert_not_called()
    assert (await mass.music.tracks.get_library_item(added.item_id)).metadata.genres == {rock.name}
    await provider.unload()
    assert provider._unsubscribe is None


async def test_map_existing_tag_without_index(mass):

    provider = await setup(mass)
    _, _, track = await records(mass)
    track.metadata.genres = {"jazz"}
    await mass.music.tracks.update_item_in_library(track.item_id, track)
    assert await apply_matches(mass, provider.index, False) == 1
    assert await apply_matches(mass, provider.index, False) == 0
    assert (await mass.music.tracks.get_library_item(track.item_id)).metadata.genres == {"jazz"}


async def test_normal_ma_refresh_persists_an_indexed_genre(mass, tmp_path):

    provider = await setup(mass)
    _, _, track = await records(mass)
    track.mbid = "33333333-3333-4333-8333-333333333333"
    path = tmp_path / "recording"
    path.write_text(json.dumps({"id": track.mbid, "genres": [{"name": "blues"}]}))
    await asyncio.to_thread(build, provider.index, [("recording", path)])
    with (
        patch.object(
            type(mass.metadata), "providers", new_callable=PropertyMock, return_value=[provider]
        ),
        patch.object(mass.metadata, "_link_track_to_musicbrainz", return_value=False),
        patch.object(mass.http_session, "get") as get,
    ):
        await mass.metadata._update_track_metadata(track)
        get.assert_not_called()
    stored = await mass.music.tracks.get_library_item(track.item_id)
    assert stored.metadata.genres == {"blues"}
    assert stored.metadata.last_refresh


async def test_existing_mapping_still_allows_missing_album_details(mass, tmp_path):

    provider = await setup(mass)
    _, album, _ = await records(mass)
    album.mbid = "44444444-2222-4222-8222-222222222222"
    album.metadata.label = "Preserve me"
    await mass.music.albums.update_item_in_library(album.item_id, album)
    await mass.music.genres.sync_media_item_genres(MediaType.ALBUM, album.item_id, {"pop"})
    releases = tmp_path / "release"
    releases.write_text(
        json.dumps(
            {
                "id": album.mbid,
                "genres": [{"name": "rock"}],
                "date": "2000-02-02",
                "label-info": [{"label": {"name": "Ignore me"}}],
            }
        )
    )
    await asyncio.to_thread(build, provider.index, [("release", releases)])
    assert await apply_matches(mass, provider.index, False) == 1
    album = await mass.music.albums.get_library_item(album.item_id)
    assert not album.metadata.genres
    assert album.metadata.label == "Preserve me"
    assert album.metadata.release_date.date().isoformat() == "2000-02-02"
    assert [
        g.name.lower()
        for g in await mass.music.genres.get_genres_for_media_item(MediaType.ALBUM, album.item_id)
    ] == ["pop"]
    assert await apply_matches(mass, provider.index, False) == 0


async def test_home_assistant_path_is_opt_in(mass):
    provider = await setup(mass)
    assert str(provider.index.parent) == mass.storage_path
    mass.config.set_raw_provider_config_value(provider.instance_id, "use_media_index", True)
    assert str(provider.index) == "/media/library_enrichment.sqlite3"


async def test_inference_needs_all_artists_and_prefers_exact_recording(mass, tmp_path):
    provider = await setup(mass)
    artist, album, _ = await records(mass)
    guest = await mass.music.artists.add_item_to_library(
        Artist(item_id="0", provider="library", name="Guest", provider_mappings=source("guest"))
    )
    duet = await mass.music.tracks.add_item_to_library(
        Track(
            item_id="0",
            provider="library",
            name="Duet",
            artists=UniqueList([artist, guest]),
            album=album,
            provider_mappings=source("duet"),
        )
    )
    mass.config.set_raw_provider_config_value(provider.instance_id, "infer_genres", True)
    genres = mass.music.genres
    await genres.sync_media_item_genres(MediaType.ALBUM, album.item_id, {"rock"})
    await genres.sync_media_item_genres(MediaType.ARTIST, artist.item_id, {"rock"})
    assert await provider.get_track_metadata(duet) is None
    await genres.sync_media_item_genres(MediaType.ARTIST, guest.item_id, {"rock"})
    assert {g.lower() for g in (await provider.get_track_metadata(duet)).genres} == {"rock"}
    duet.mbid = "33333333-3333-4333-8333-333333333333"
    path = tmp_path / "recording"
    path.write_text(json.dumps({"id": duet.mbid, "genres": [{"name": "jazz"}]}))
    await asyncio.to_thread(build, provider.index, [("recording", path)])
    assert (await provider.get_track_metadata(duet)).genres == {"jazz"}
    duet.metadata.genres = {"ambient"}
    assert await provider.get_track_metadata(duet) is None
