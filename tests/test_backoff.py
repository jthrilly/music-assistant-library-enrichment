import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import pytest
from music_assistant_models.enums import MediaType, ProviderFeature
from music_assistant_models.errors import RateLimited, RetriesExhausted
from music_assistant_models.media_items import Artist, Track

from library_enrichment.engine import Engine
from library_enrichment.lastfm import LookupFailed
from library_enrichment.queue import DAY, Item, Queue, Result
from library_enrichment.report import dashboard

artist = Item(MediaType.ARTIST, "1", "a", "Artist")
album = Item(MediaType.ALBUM, "2", "b", "Album")
track = Item(MediaType.TRACK, "3", "t", "Track")


def make_engine():
    mass = MagicMock()
    mass.music.active_sync_tasks = []
    mass.metadata.providers = []
    mass.metadata.update_metadata = AsyncMock()
    return Engine(mass, MagicMock(), None, apply_matches=False, force_missing=False)


@pytest.fixture
async def queue():
    async with aiosqlite.connect(":memory:") as db:
        q = Queue(db)
        await q.initialize()
        yield q


async def test_timeout_stops_artists_but_not_albums(queue):
    engine = make_engine()
    another = replace(artist, key="4")
    await queue.reconcile([artist, another, album])
    now = int(time.time())
    engine.process = AsyncMock(side_effect=[TimeoutError, Result("checked", "ok", now + DAY)])
    delay = await engine.run(queue, 10, False)
    assert [c.args[1] for c in engine.process.await_args_list] == [artist, album]
    assert 899 <= delay <= 901
    assert not await queue.batch(10)
    assert await queue.db.execute_fetchall("SELECT attempts,state FROM items WHERE id='4'") == [
        (0, "pending")
    ]
    assert "Artist checks paused" in await dashboard(queue.db, False, False, False)
    with patch("library_enrichment.queue.time.time", return_value=now + 1100):
        assert await queue.batch(10) == [another, replace(artist, attempts=1)]


async def test_wrapped_rate_limit_survives_reload(tmp_path):
    path = tmp_path / "queue.sqlite3"
    engine = make_engine()
    error = RetriesExhausted("Request deferred")
    error.__cause__ = RateLimited("limit", backoff_time=7200)
    now = int(time.time())
    async with aiosqlite.connect(path) as db:
        q = Queue(db)
        await q.initialize()
        await q.reconcile([artist, track])
        engine.read = AsyncMock(
            side_effect=[
                Artist(item_id="1", provider="library", name="A", provider_mappings=set()),
                Track(item_id="3", provider="library", name="T", provider_mappings=set()),
            ]
        )
        engine.mass.metadata.update_metadata.side_effect = error
        assert await engine.run(q, 10, False) >= 7199
        engine.mass.metadata.update_metadata.assert_awaited_once()
    async with aiosqlite.connect(path) as db:
        q = Queue(db)
        await q.initialize()
        await q.pause("native", now + 300)
        assert await q.paused_until("native") >= now + 7200
        assert await q.next_delay() >= 7199
        assert not await q.batch(10)
        assert await db.execute_fetchall("SELECT state,attempts FROM items WHERE kind='track'") == [
            ("pending", 0)
        ]


async def test_native_provider_already_limited(queue):
    engine = make_engine()
    engine.mass.metadata.providers = [
        SimpleNamespace(rate_limited=True, supported_features={ProviderFeature.ARTIST_METADATA})
    ]
    engine.read = AsyncMock(
        return_value=Artist(item_id="1", provider="library", name="A", provider_mappings=set())
    )
    await queue.reconcile([artist])
    delay = await engine.run(queue, 1, False)
    engine.mass.metadata.update_metadata.assert_not_called()
    assert 299 <= delay <= 300
    assert await queue.db.execute_fetchall("SELECT attempts,checked FROM items") == [(0, 0)]


async def test_recheck_and_mode_change_keep_backoff(queue):
    await queue.reconcile([artist, track, album])
    await queue.set_mode("off")
    future = int(time.time()) + DAY
    await queue.finish(artist, Result("retry", "TimeoutError", future))
    await queue.finish(track, Result("retry", "Last.fm HTTP 429", future))
    await queue.finish(album, Result("checked", "ok", future))
    await queue.set_mode("suggest")
    await queue.retry_review()
    assert not await queue.batch(10)
    assert await queue.db.execute_fetchall("SELECT attempts FROM items WHERE state='retry'") == [
        (1,),
        (1,),
    ]


async def test_lastfm_throttle_isolated_from_native_work(queue):
    engine = make_engine()
    engine.client = AsyncMock()
    engine.client.lookup.side_effect = LookupFailed("Last.fm HTTP 429", 3600)
    engine.protected = AsyncMock(return_value="")
    song = Track(item_id="3", provider="library", name="T", provider_mappings=set())
    song.metadata.last_refresh = int(time.time())
    singer = Artist(item_id="1", provider="library", name="A", provider_mappings=set())
    engine.read = AsyncMock(side_effect=[song, song, singer, singer])
    await queue.reconcile([track, replace(track, key="4"), artist])
    delay = await engine.run(queue, 5, False)
    engine.client.lookup.assert_awaited_once()
    engine.mass.metadata.update_metadata.assert_awaited_once()
    assert 3599 <= delay <= 3601
    assert await queue.db.execute_fetchall("SELECT state,attempts FROM items ORDER BY id") == [
        ("checked", 0),
        ("retry", 1),
        ("waiting", 0),
    ]
    html = await dashboard(queue.db, False, True, False)
    assert "Last.fm checks paused" in html and "Eligible from" in html


async def test_batch_yields_without_losing_work(queue):
    engine = make_engine()
    await queue.reconcile([track, artist])
    engine.process = AsyncMock(return_value=Result("checked", "ok", int(time.time()) + DAY))
    with patch("library_enrichment.engine.time", wraps=time) as clock:
        clock.monotonic.side_effect = [0, 0, 610]
        delay = await engine.run(queue, 10, False)
    assert await queue.batch(10) == [artist]
    assert delay == 60
