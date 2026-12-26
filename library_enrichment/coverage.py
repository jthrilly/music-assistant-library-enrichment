from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from music_assistant.constants import (
    DB_TABLE_ALBUM_TRACKS,
    DB_TABLE_ARTISTS,
    DB_TABLE_GENRE_MEDIA_ITEM_EXCLUSION,
    DB_TABLE_GENRE_MEDIA_ITEM_MAPPING,
    DB_TABLE_GENRES,
    DB_TABLE_PROVIDER_MAPPINGS,
    DB_TABLE_TRACK_ARTISTS,
    DB_TABLE_TRACKS,
)

if TYPE_CHECKING:
    from music_assistant.helpers.database import DatabaseConnection

PAGE_SIZE = 50
MEDIA_TYPES = ("track", "artist", "album", "playlist", "audiobook", "podcast")

# Multiple sources may represent one library item. Only active genre links count.
LIBRARY = f"""
    SELECT DISTINCT media_type, item_id
    FROM {DB_TABLE_PROVIDER_MAPPINGS}
    WHERE in_library=1 AND media_type IN :kinds
"""
MAPPINGS = f"""
    SELECT m.media_type, m.media_id, g.name
    FROM {DB_TABLE_GENRE_MEDIA_ITEM_MAPPING} m
    JOIN {DB_TABLE_GENRES} g ON g.item_id=m.genre_id
    WHERE g.is_excluded=0
"""
DIRECT = """EXISTS (SELECT 1 FROM mapped m
    WHERE m.media_type=i.media_type AND m.media_id=i.item_id)"""
ALBUM_GENRES = f"""
    FROM {DB_TABLE_ALBUM_TRACKS} a
    JOIN mapped m ON m.media_type='album' AND m.media_id=a.album_id
    WHERE a.track_id=i.item_id
"""


@dataclass(frozen=True)
class Counts:
    kind: str
    total: int = 0
    mapped: int = 0
    album_only: int = 0


async def coverage(db: DatabaseConnection) -> list[Counts]:
    rows = await db.get_rows_from_query(
        f"""WITH library AS ({LIBRARY}), mapped AS NOT MATERIALIZED ({MAPPINGS}),
        counts AS (
            SELECT i.media_type, CASE
                WHEN {DIRECT} THEN 1
                WHEN i.media_type='track' AND EXISTS (SELECT 1 {ALBUM_GENRES}) THEN 2
                ELSE 0 END AS source
            FROM library i
        )
        SELECT media_type, COUNT(*) AS total, SUM(source=1) AS linked, SUM(source=2) AS via_album
        FROM counts GROUP BY media_type""",
        {"kinds": MEDIA_TYPES},
    )
    by_kind = {
        r["media_type"]: Counts(r["media_type"], r["total"], r["linked"], r["via_album"])
        for r in rows
    }
    return [by_kind.get(kind, Counts(kind)) for kind in MEDIA_TYPES]


async def unmapped_tracks(db: DatabaseConnection, page: int) -> list[tuple[str, str, str]]:
    rows = await db.get_rows_from_query(
        f"""WITH library AS ({LIBRARY}), mapped AS NOT MATERIALIZED ({MAPPINGS})
        SELECT t.name, t.version,
            (SELECT group_concat(ar.name, ', ') FROM {DB_TABLE_TRACK_ARTISTS} ta
             JOIN {DB_TABLE_ARTISTS} ar ON ar.item_id=ta.artist_id
             WHERE ta.track_id=i.item_id) AS artists,
            (SELECT group_concat(DISTINCT m.name) {ALBUM_GENRES}) AS album_genres,
            EXISTS (SELECT 1 FROM {DB_TABLE_GENRE_MEDIA_ITEM_EXCLUSION} e
                    WHERE e.media_type='track' AND e.media_id=i.item_id) AS exclusions
        FROM library i JOIN {DB_TABLE_TRACKS} t ON t.item_id=i.item_id
        WHERE NOT {DIRECT} ORDER BY i.item_id DESC""",
        {"kinds": ("track",)},
        limit=PAGE_SIZE,
        offset=(page - 1) * PAGE_SIZE,
    )
    result: list[tuple[str, str, str]] = []
    for row in rows:
        title = row["name"]
        if row["version"]:
            title += f" ({row['version']})"
        if row["artists"]:
            title = f"{row['artists']} — {title}"
        note = "Exclusions set" if row["exclusions"] else "Review"
        result.append((title, row["album_genres"] or "—", note))
    return result
