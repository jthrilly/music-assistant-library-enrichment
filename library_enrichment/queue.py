from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import aiosqlite
from music_assistant_models.enums import MediaType

if TYPE_CHECKING:
    from music_assistant_models.media_items import MediaItem

KINDS = (
    MediaType.TRACK,
    MediaType.ARTIST,
    MediaType.ALBUM,
    MediaType.PLAYLIST,
    MediaType.AUDIOBOOK,
    MediaType.PODCAST,
)
DAY = 86400


@dataclass(frozen=True)
class Item:
    kind: MediaType
    key: str
    fingerprint: str
    label: str
    attempts: int = 0
    force: bool = False

    @classmethod
    def from_media(cls, media: MediaItem) -> Item | None:
        sources = sorted(
            (p.provider_instance, p.item_id) for p in media.provider_mappings if p.in_library
        )
        if media.provider != "library" or not sources:
            return None
        digest = hashlib.sha256(json.dumps(sources).encode()).hexdigest()
        artist = getattr(media, "artist_str", "")
        label = " — ".join(filter(None, [artist, media.name]))
        if media.version:
            label += f" ({media.version})"
        return cls(media.media_type, str(media.item_id), digest, label)

    def matches(self, media: MediaItem) -> bool:
        current = Item.from_media(media)
        return current is not None and (current.kind, current.key, current.fingerprint) == (
            self.kind,
            self.key,
            self.fingerprint,
        )


@dataclass(frozen=True)
class Result:
    state: str
    note: str
    due: int
    scan: bool = False


class Queue:
    def __init__(self, db: aiosqlite.Connection) -> None:
        self.db = db

    async def initialize(self) -> None:
        await self.db.executescript("""
            CREATE TABLE IF NOT EXISTS items(
              kind TEXT, id TEXT, identity TEXT, label TEXT, rank INTEGER,
              state TEXT DEFAULT 'pending', note TEXT DEFAULT '', due INTEGER DEFAULT 0,
              attempts INTEGER DEFAULT 0, checked INTEGER DEFAULT 0, scan INTEGER DEFAULT 0, force_refresh INTEGER DEFAULT 0,
              PRIMARY KEY(kind,id));
            CREATE TABLE IF NOT EXISTS options(key TEXT PRIMARY KEY,value TEXT);
            CREATE INDEX IF NOT EXISTS next_item ON items(due,rank);
            CREATE TABLE IF NOT EXISTS audit(
              stamp INTEGER, id TEXT, identity TEXT, genre_id TEXT, genre TEXT, evidence TEXT);
        """)
        await self.db.commit()

    async def reconcile(self, inventory: list[Item]) -> None:
        # Only prune after a complete inventory. An interrupted scan keeps the old queue.
        await self.db.execute("UPDATE items SET rank=NULL")
        await self.db.executemany(
            """
            INSERT INTO items(kind,id,identity,label,rank) VALUES(?,?,?,?,?)
            ON CONFLICT(kind,id) DO UPDATE SET
              rank=excluded.rank, label=excluded.label,
              force_refresh=CASE WHEN identity=excluded.identity THEN force_refresh ELSE 0 END,
              state=CASE WHEN identity=excluded.identity THEN state ELSE 'pending' END,
              note=CASE WHEN identity=excluded.identity THEN note ELSE '' END,
              attempts=CASE WHEN identity=excluded.identity THEN attempts ELSE 0 END,
              checked=CASE WHEN identity=excluded.identity THEN checked ELSE 0 END,
              due=CASE WHEN identity=excluded.identity THEN due ELSE 0 END,
              identity=excluded.identity
            """,
            ((i.kind.value, i.key, i.fingerprint, i.label, n) for n, i in enumerate(inventory)),
        )
        await self.db.execute("DELETE FROM items WHERE rank IS NULL")
        await self.db.commit()

    async def pause(self, scope: str, until: int) -> None:
        await self.db.execute(
            """INSERT INTO options VALUES(?,?) ON CONFLICT(key) DO UPDATE SET
            value=max(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER))""",
            (f"pause:{scope}", until),
        )
        await self.db.commit()

    async def paused_until(self, scope: str) -> int:
        async with self.db.execute(
            "SELECT value FROM options WHERE key=?", (f"pause:{scope}",)
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0

    async def next_delay(self) -> int | None:
        async with self.db.execute(
            """SELECT min(max(due, coalesce(CAST(value AS INTEGER),0)))
            FROM items LEFT JOIN options ON key='pause:' || kind
            WHERE state IN ('pending','retry','waiting') OR due<=?""",
            (int(time.time()),),
        ) as cur:
            row = await cur.fetchone()
            if not row or row[0] is None:
                return None
            return max(60, int(row[0]) - int(time.time()))

    async def batch(self, limit: int) -> list[Item]:
        async with self.db.execute(
            """
            SELECT kind,id,identity,label,attempts,force_refresh
            FROM items LEFT JOIN options ON key='pause:' || kind
            WHERE max(due, coalesce(CAST(value AS INTEGER),0))<=?
            ORDER BY state='retry',due,rank LIMIT ?""",
            (int(time.time()), limit),
        ) as cur:
            return [
                Item(MediaType(row[0]), row[1], row[2], row[3], row[4], bool(row[5]))
                async for row in cur
            ]

    async def finish(self, item: Item, outcome: Result) -> None:
        await self.db.execute(
            """UPDATE items SET state=?,note=?,due=?,attempts=?,checked=?,
            force_refresh=CASE WHEN ? THEN force_refresh ELSE 0 END, scan=max(scan,?) WHERE kind=? AND id=? AND identity=?""",
            (
                outcome.state,
                outcome.note,
                outcome.due,
                item.attempts + int(outcome.state == "retry")
                if outcome.state in ("waiting", "retry")
                else 0,
                int(time.time()),
                outcome.state == "retry",
                outcome.scan,
                item.kind.value,
                item.key,
                item.fingerprint,
            ),
        )
        await self.db.commit()

    async def mark_full_refresh(self) -> None:
        await self.db.execute("INSERT OR REPLACE INTO options VALUES('refresh_all','yes')")
        await self.db.commit()

    async def full_refresh_pending(self) -> bool:
        return bool(await self.db.execute_fetchall("SELECT 1 FROM options WHERE key='refresh_all'"))

    async def request_refresh(self) -> None:
        await self.db.execute("DELETE FROM options WHERE key='refresh_all'")
        await self.db.execute(
            "UPDATE items SET due=0,force_refresh=1,attempts=0,checked=0,state='pending',note=''"
        )
        await self.db.commit()

    async def refreshed(self, item: Item) -> None:
        await self.db.execute(
            "UPDATE items SET force_refresh=0 WHERE kind=? AND id=? AND identity=?",
            (item.kind.value, item.key, item.fingerprint),
        )
        await self.db.commit()

    async def set_mode(self, mode: str) -> None:
        previous = list(
            await self.db.execute_fetchall("SELECT value FROM options WHERE key='mode'")
        )
        if previous and previous[0][0] != mode:
            await self.db.execute(
                "UPDATE items SET due=0,attempts=0 WHERE kind='track' AND state IN ('review','suggested')"
            )
        await self.db.execute("INSERT OR REPLACE INTO options VALUES('mode',?)", (mode,))
        await self.db.commit()

    async def retry_review(self) -> None:
        await self.db.execute(
            "UPDATE items SET due=0,attempts=0 WHERE kind='track' AND state IN ('review','suggested')"
        )
        await self.db.commit()

    async def record_link(self, item: Item, genre_id: str, genre: str, evidence: str) -> None:
        await self.db.execute(
            "INSERT INTO audit VALUES(?,?,?,?,?,?)",
            (int(time.time()), item.key, item.fingerprint, genre_id, genre, evidence),
        )
        await self.db.commit()

    async def scan_due(self) -> bool:
        return bool(await self.db.execute_fetchall("SELECT 1 FROM items WHERE scan=1 LIMIT 1"))

    async def scan_queued(self) -> None:
        await self.db.execute("UPDATE items SET scan=0 WHERE scan=1")
        await self.db.commit()
