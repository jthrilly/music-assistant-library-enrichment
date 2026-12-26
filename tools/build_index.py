"""Build the optional local index from extracted MusicBrainz JSON lines."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

KINDS = ("artist", "release", "release-group", "recording")


def add_item(db: sqlite3.Connection, kind: str, item: dict[str, Any]) -> None:
    if not item.get("id"):
        return
    mbid = str(UUID(item["id"]))
    for genre in item.get("genres") or ():
        name = genre["name"].strip()
        if name and genre.get("count", 1) > 0:
            db.execute("INSERT OR IGNORE INTO genres VALUES (?,?,?)", (kind, mbid, name))
    if kind != "release":
        return
    labels = {
        info["label"]["name"].strip()
        for info in item.get("label-info") or ()
        if (info.get("label") or {}).get("name")
    }
    label = labels.pop() if len(labels) == 1 else None
    released = item.get("date") or ""
    try:
        released = date.fromisoformat(released).isoformat() if len(released) == 10 else None
    except ValueError:
        released = None
    if label or released:
        db.execute("INSERT OR REPLACE INTO releases VALUES (?,?,?)", (mbid, label, released))
    add_item(db, "release-group", item.get("release-group") or {})
    for medium in item.get("media") or ():
        for track in medium.get("tracks") or ():
            add_item(db, "recording", track.get("recording") or {})


def build(output: Path, inputs: list[tuple[str, Path]]) -> None:
    if output.resolve() in {path.resolve() for _, path in inputs}:
        raise ValueError("Choose a separate output file")
    with TemporaryDirectory(dir=output.parent) as folder:
        temp = Path(folder) / "stage.db"
        with closing(sqlite3.connect(temp)) as db:
            db.executescript("""
                PRAGMA user_version=1;
                CREATE TABLE genres(kind TEXT, mbid TEXT, name TEXT COLLATE NOCASE,
                                   PRIMARY KEY(kind, mbid, name)) WITHOUT ROWID;
                CREATE TABLE releases(mbid TEXT PRIMARY KEY, label TEXT, released TEXT) WITHOUT ROWID;
            """)
            for kind, path in inputs:
                with path.open(encoding="utf-8") as lines:
                    for number, line in enumerate(lines, 1):
                        if line.strip():
                            add_item(db, kind, json.loads(line))
                        if number % 10000 == 0:
                            db.commit()
            db.commit()
            if not db.total_changes:
                raise ValueError("No usable metadata found")
            for kind, count in db.execute("SELECT kind, COUNT(*) FROM genres GROUP BY kind"):
                print(f"{kind} genre entries: {count:,}")
            print(
                "Releases with a date or label:",
                db.execute("SELECT COUNT(*) FROM releases").fetchone()[0],
            )
        temp.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    for kind in KINDS:
        parser.add_argument("--" + kind, type=Path, action="append", dest=kind, default=[])
    args = parser.parse_args()
    build(args.output, [(kind, path) for kind in KINDS for path in vars(args)[kind]])
