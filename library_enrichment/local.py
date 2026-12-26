from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from music_assistant.constants import (
    DB_TABLE_ALBUM_TRACKS,
    DB_TABLE_ALBUMS,
    DB_TABLE_ARTISTS,
    DB_TABLE_EXTERNAL_ID_LOOKUP,
    DB_TABLE_GENRE_MEDIA_ITEM_EXCLUSION,
    DB_TABLE_GENRE_MEDIA_ITEM_MAPPING,
    DB_TABLE_GENRES,
    DB_TABLE_PROVIDER_MAPPINGS,
    DB_TABLE_TRACK_ARTISTS,
    DB_TABLE_TRACKS,
)
from music_assistant_models.enums import ExternalID, MediaType
from music_assistant_models.errors import MediaNotFoundError
from music_assistant_models.media_items import Album, Artist, Track

from .offline import KINDS, lookup, missing_fields

if TYPE_CHECKING:
    from pathlib import Path

    from music_assistant.helpers.database import DatabaseConnection
    from music_assistant.mass import MusicAssistant

    from .offline import Evidence, Key

TABLES = {
    MediaType.ARTIST: DB_TABLE_ARTISTS,
    MediaType.ALBUM: DB_TABLE_ALBUMS,
    MediaType.TRACK: DB_TABLE_TRACKS,
}
BATCH = 100
# Require a single album and the same direct genre on every credited artist.
AGREEMENT = f"""
    SELECT a.track_id, g.name FROM {DB_TABLE_ALBUM_TRACKS} a
    JOIN {DB_TABLE_GENRE_MEDIA_ITEM_MAPPING} m ON m.media_type='album'
        AND m.media_id=a.album_id AND m.is_derived=0
    JOIN {DB_TABLE_GENRES} g ON g.item_id=m.genre_id AND g.is_excluded=0
    WHERE a.track_id IN :ids
    AND NOT EXISTS (SELECT 1 FROM {DB_TABLE_ALBUM_TRACKS} other
        WHERE other.track_id=a.track_id AND other.album_id!=a.album_id)
    AND EXISTS (SELECT 1 FROM {DB_TABLE_TRACK_ARTISTS} t WHERE t.track_id=a.track_id)
    AND NOT EXISTS (SELECT 1 FROM {DB_TABLE_TRACK_ARTISTS} t
        WHERE t.track_id=a.track_id AND NOT EXISTS (
            SELECT 1 FROM {DB_TABLE_GENRE_MEDIA_ITEM_MAPPING} ar
            WHERE ar.media_type='artist' AND ar.media_id=t.artist_id
                AND ar.genre_id=m.genre_id AND ar.is_derived=0))
"""


async def agreement(db: DatabaseConnection, ids: list[int]) -> dict[int, set[str]]:
    result: dict[int, set[str]] = {}
    if ids:
        for row in await db.get_rows_from_query(AGREEMENT, {"ids": ids}, limit=0):
            result.setdefault(row["track_id"], set()).add(row["name"])
    return result


async def protected(mass: MusicAssistant, kind: MediaType, item_id: str) -> bool:
    genres = mass.music.genres
    return await genres.has_genre_mappings(kind, item_id) or bool(
        await genres.get_genre_exclusions_for_media_item(kind, item_id)
    )


async def apply_matches(mass: MusicAssistant, index: Path, infer: bool) -> int:
    db = mass.music.database
    indexed = await asyncio.to_thread(index.is_file)
    changed = 0
    for kind, table in TABLES.items():
        cursor = 0
        while rows := await db.get_rows_from_query(
            f"""SELECT i.item_id,
                json_array_length(i.metadata, '$.genres') > 0 AS tagged,
                (SELECT json_group_array(json_array(x.external_id_type,x.external_id))
                 FROM {DB_TABLE_EXTERNAL_ID_LOOKUP} x
                 WHERE x.media_type=:kind AND x.item_id=i.item_id) AS ids
                FROM {table} i WHERE i.item_id>:cursor
                AND EXISTS (SELECT 1 FROM {DB_TABLE_PROVIDER_MAPPINGS} p
                    WHERE p.media_type=:kind AND p.item_id=i.item_id AND p.in_library=1)
                AND ((:album_details AND (
                        json_extract(i.metadata, '$.label') IS NULL
                        OR json_extract(i.metadata, '$.release_date') IS NULL))
                    OR (NOT EXISTS (SELECT 1 FROM {DB_TABLE_GENRE_MEDIA_ITEM_MAPPING} m
                        WHERE m.media_type=:kind AND m.media_id=i.item_id)
                    AND NOT EXISTS (SELECT 1 FROM {DB_TABLE_GENRE_MEDIA_ITEM_EXCLUSION} e
                        WHERE e.media_type=:kind AND e.media_id=i.item_id)))
                ORDER BY i.item_id""",
            {
                "kind": kind.value,
                "cursor": cursor,
                "album_details": indexed and kind == MediaType.ALBUM,
            },
            limit=BATCH,
        ):
            cursor = rows[-1]["item_id"]
            keys = {
                row["item_id"]: {
                    (KINDS[ExternalID(k)], value.lower())
                    for k, value in json.loads(row["ids"])
                    if k in KINDS
                }
                for row in rows
            }
            data = (
                await asyncio.to_thread(lookup, index, set().union(*keys.values()))
                if indexed
                else {}
            )
            inferred = {}
            if infer and kind == MediaType.TRACK:
                inferred = await agreement(
                    db, [item_id for item_id, ids in keys.items() if ids.isdisjoint(data)]
                )
            for row in rows:
                item_id = row["item_id"]
                if not row["tagged"] and item_id not in inferred and keys[item_id].isdisjoint(data):
                    continue
                try:
                    changed += await _apply(mass, kind, item_id, data, inferred.get(item_id))
                except MediaNotFoundError:
                    continue
                await asyncio.sleep(0)
            await asyncio.sleep(0)
    return changed


async def _apply(
    mass: MusicAssistant,
    kind: MediaType,
    item_id: int,
    data: dict[Key, Evidence],
    inferred: set[str] | None,
) -> bool:
    controller = mass.music.get_controller(kind)
    item = await controller.get_library_item(item_id)
    if not isinstance(item, (Artist, Album, Track)) or not any(
        mapping.in_library for mapping in item.provider_mappings
    ):
        return False
    update = missing_fields(item, data, inferred)
    names = item.metadata.genres
    if await protected(mass, kind, item.item_id):
        if not update or not (update.label or update.release_date):
            return False
        update.genres = None
        names = None
    if update:
        values = {
            field: value
            for field, value in (
                ("genres", update.genres),
                ("label", update.label),
                ("release_date", update.release_date),
            )
            if value
        }
        await controller.replace_metadata(item_id, values)
        names = update.genres or names
    if names and not await mass.music.genres.has_genre_mappings(kind, item_id):
        linked = await mass.music.genres.sync_media_item_genres(kind, item_id, set(names))
        return bool(linked or update)
    return bool(update)
