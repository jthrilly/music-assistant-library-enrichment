from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from music_assistant_models.enums import ExternalID, MediaType
from music_assistant_models.media_items import MediaItemMetadata

if TYPE_CHECKING:
    from pathlib import Path

    from music_assistant_models.media_items import Album, Artist, Track

INDEX_NAME = "library_enrichment.sqlite3"
KINDS = {
    ExternalID.MB_RECORDING: "recording",
    ExternalID.MB_ALBUM: "release",
    ExternalID.MB_RELEASEGROUP: "release-group",
    ExternalID.MB_ARTIST: "artist",
}
type Key = tuple[str, str]


@dataclass(frozen=True)
class Evidence:
    genres: frozenset[str] = frozenset()
    label: str | None = None
    release_date: datetime | None = None


def keys_for(item: Artist | Album | Track) -> set[Key]:
    return {(KINDS[k], value.lower()) for k, value in item.external_ids if k in KINDS}


def lookup(path: Path, keys: set[Key]) -> dict[Key, Evidence]:
    if not keys or path.is_symlink() or not path.is_file():
        return {}
    result: dict[Key, Evidence] = {}
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("Unsupported Library Enrichment index version")
        for key in keys:
            genres = frozenset(
                row[0] for row in db.execute("SELECT name FROM genres WHERE kind=? AND mbid=?", key)
            )
            label = None
            released = None
            if key[0] == "release" and (
                row := db.execute(
                    "SELECT label, released FROM releases WHERE mbid=?", (key[1],)
                ).fetchone()
            ):
                label = row[0]
                if row[1]:
                    released = datetime.fromisoformat(row[1]).replace(tzinfo=UTC)
            if genres or label or released:
                result[key] = Evidence(genres, label, released)
    return result


def missing_fields(
    item: Artist | Album | Track, data: dict[Key, Evidence], fallback: set[str] | None = None
) -> MediaItemMetadata | None:
    kinds = {
        MediaType.TRACK: ("recording",),
        MediaType.ALBUM: ("release", "release-group"),
        MediaType.ARTIST: ("artist",),
    }
    result = MediaItemMetadata()
    keys = keys_for(item)
    for kind in kinds[item.media_type]:
        matches = [key for key in keys if key[0] == kind]
        if len(matches) != 1 or not (match := data.get(matches[0])):
            continue
        if not item.metadata.genres and match.genres:
            result.genres = (result.genres or set()) | match.genres
        if not item.metadata.label and match.label:
            result.label = match.label
        if not item.metadata.release_date and match.release_date:
            result.release_date = match.release_date
    if fallback and not item.metadata.genres and not result.genres:
        result.genres = fallback
    return result if result.genres or result.label or result.release_date else None
