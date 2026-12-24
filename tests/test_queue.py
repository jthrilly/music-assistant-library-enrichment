import asyncio
import time
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from music_assistant_models.enums import MediaType

from library_enrichment.engine import Engine
from library_enrichment.queue import DAY, Item, Queue, Result
from library_enrichment.report import dashboard

one = Item(MediaType.TRACK, "1", "first", "<script>one</script>")
two = Item(MediaType.ALBUM, "1", "second", "Album")


async def test_restart_remove_and_changed_source(tmp_path):
    dbfile = tmp_path / "queue.sqlite3"
    async with aiosqlite.connect(dbfile) as db:
        q = Queue(db)
        await q.initialize()
        await q.reconcile([one, two])
        await q.finish(one, Result("checked", "done", int(time.time()) + DAY))
    async with aiosqlite.connect(dbfile) as db:
        q = Queue(db)
        assert await q.batch(10) == [two]
        changed = replace(one, fingerprint="replaced")
        await q.reconcile([changed])
        assert await q.batch(10) == [changed]


async def test_review_queue_and_escaping():
    async with aiosqlite.connect(":memory:") as db:
        q = Queue(db)
        await q.initialize()
        await q.reconcile([one, two])
        await q.finish(one, Result("review", "<tag>", int(time.time()) + DAY))
        await q.finish(two, Result("checked", "OK", int(time.time()) + DAY))
        assert not await q.batch(10)
        html = await dashboard(db, False, True, False)
        assert "&lt;script&gt;" in html and "<script>" not in html and "&lt;tag&gt;" in html
        await q.retry_review()
        assert await q.batch(10) == [one]


async def test_retry_and_cancel():
    mass = MagicMock()
    mass.music.active_sync_tasks = []
    engine = Engine(mass, MagicMock(), None, apply_matches=False, force_missing=False)
    async with aiosqlite.connect(":memory:") as db:
        q = Queue(db)
        await q.initialize()
        await q.reconcile([one, two])
        engine.process = AsyncMock(side_effect=[TimeoutError, asyncio.CancelledError])
        with pytest.raises(asyncio.CancelledError):
            await engine.run(q, 2, False)
        assert await q.batch(10) == [two]
        assert await db.execute_fetchall("SELECT state,attempts FROM items WHERE kind='track'") == [
            ("retry", 1)
        ]
        mass.music.active_sync_tasks = ["sync"]
        assert await engine.run(q, 1, True)
        assert engine.process.await_count == 2


async def test_single_scan_after_batch():
    mass = MagicMock()
    mass.music.active_sync_tasks = []
    mass.music.genres.scan_mappings = AsyncMock(return_value={"status": "triggered"})
    engine = Engine(mass, MagicMock(), None, apply_matches=False, force_missing=False)
    async with aiosqlite.connect(":memory:") as db:
        q = Queue(db)
        await q.initialize()
        await q.reconcile([one, two])
        engine.process = AsyncMock(
            return_value=Result("checked", "done", int(time.time()) + DAY, True)
        )
        assert not await engine.run(q, 2, False)
        assert not await q.scan_due()
        mass.music.genres.scan_mappings.assert_awaited_once()


async def test_mode_requeues_only_unresolved_tracks():
    async with aiosqlite.connect(":memory:") as db:
        q = Queue(db)
        await q.initialize()
        await q.reconcile([one, two])
        await q.set_mode("off")
        await q.finish(one, Result("review", "Last.fm off", int(time.time()) + DAY))
        await q.finish(two, Result("checked", "OK", int(time.time()) + DAY))
        await q.set_mode("suggest")
        assert await q.batch(2) == [one]
        await q.finish(one, Result("suggested", "Rock", int(time.time()) + DAY))
        await q.set_mode("apply")
        assert await q.batch(2) == [one]


async def test_force_request_survives_restart_and_discovery(tmp_path):
    path = tmp_path / "jobs.sqlite3"
    async with aiosqlite.connect(path) as db:
        q = Queue(db)
        await q.initialize()
        await q.mark_full_refresh()
    async with aiosqlite.connect(path) as db:
        q = Queue(db)
        assert await q.full_refresh_pending()
        await q.reconcile([one, two])
        await q.request_refresh()
        assert not await q.full_refresh_pending()
        await q.reconcile([one, two])
        assert [i.force for i in await q.batch(2)] == [True, True]
        await q.refreshed(one)
        await q.finish(one, Result("retry", "Last.fm timeout", int(time.time()) - 1))
        assert {i.kind: i.force for i in await q.batch(2)} == {
            MediaType.ALBUM: True,
            MediaType.TRACK: False,
        }


async def test_all_review_items_remain_accessible():
    async with aiosqlite.connect(":memory:") as db:
        q = Queue(db)
        await q.initialize()
        await q.reconcile([replace(one, key=str(n), label=f"Row {n}") for n in range(130)])
        await db.execute("UPDATE items SET state='review'")
        first = await dashboard(db, False, True, False)
        second = await dashboard(db, False, True, False, 2)
        assert "?page=2" in first and "?page=1" in second
        assert first.count("<td>Row ") == 100 and second.count("<td>Row ") == 30
