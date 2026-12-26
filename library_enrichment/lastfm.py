from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp
from music_assistant.helpers.throttle_retry import parse_retry_after

if TYPE_CHECKING:
    from music_assistant_models.media_items import Track

ROOT = "https://ws.audioscrobbler.com/2.0/"
FAMILIES = {
    "Rock": "rock|alternative rock|indie rock|classic rock|post rock|progressive rock|hard rock|psychedelic rock|garage rock|math rock|shoegaze",
    "Pop": "pop|indie pop|dream pop|synthpop|synth pop|dance pop|art pop|electropop",
    "Electronic": "electronic|electronica|edm|house|techno|idm|trance|drum and bass|downtempo|deep house|dubstep|breakbeat|trip hop",
    "Ambient": "ambient|dark ambient|drone ambient|ambient electronic",
    "Classical": "classical|baroque|romantic classical|orchestral|chamber music",
    "modern classical": "modern classical|contemporary classical|neoclassical|neo classical",
    "Folk": "folk|indie folk|folk rock|contemporary folk",
    "Jazz": "jazz|bebop|cool jazz|nu jazz|jazz fusion|smooth jazz",
    "Hip Hop": "hip hop|hiphop|rap|alternative hip hop|instrumental hip hop",
    "Metal": "metal|heavy metal|death metal|black metal|progressive metal|thrash metal",
    "Punk": "punk|punk rock|pop punk|post punk|hardcore punk",
    "Country": "country|alt country|americana|country rock",
    "Soul": "soul|neo soul|motown",
    "Blues": "blues|delta blues|electric blues",
    "R&B": "r b|rnb|rhythm and blues|contemporary r b",
    "Soundtrack": "soundtrack|original score|film score|film music",
    "Singer-Songwriter": "singer songwriter",
    "Reggae": "reggae|roots reggae|dub reggae",
    "Disco": "disco|nu disco",
    "Funk": "funk",
    "Dance": "dance|eurodance",
    "Experimental": "experimental|avant garde|musique concrete",
    "Acoustic": "acoustic",
    "Latin": "latin|latin pop",
    "Gospel": "gospel",
    "Bluegrass": "bluegrass",
    "New Age": "new age",
}
TAGS = {tag: genre for genre, tags in FAMILIES.items() for tag in tags.split("|")}


def normal(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def families(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return []
    rows = value.get("tag", [])
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        return []
    tags = [
        normal(row["name"])
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("name"), str)
    ]
    return list(dict.fromkeys(TAGS[t] for t in tags if t in TAGS))


@dataclass(frozen=True)
class Match:
    genre: str
    reason: str


class LookupFailed(Exception):
    """A lookup could not complete and may be retried."""

    def __init__(self, message: str, delay: int = 300) -> None:
        super().__init__(message)
        self.delay = delay


class LastFM:
    def __init__(self, session: aiohttp.ClientSession, key: str) -> None:
        self.session = session
        self.key = key
        self.next_request = 0.0
        self.pause_until = 0.0

    async def fetch(self, kind: str, artist: str, title: str) -> dict[str, Any]:
        if time.monotonic() < self.pause_until:
            raise LookupFailed("Last.fm temporarily paused")
        await asyncio.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + 1.05
        params = {
            "method": kind + ".getInfo",
            "artist": artist,
            kind: title,
            "api_key": self.key,
            "format": "json",
            "autocorrect": "0",
        }
        delay = 300
        try:
            async with self.session.get(
                ROOT, params=params, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=15)
            ) as response:
                header = response.headers.get("Retry-After")
                if isinstance(header, str):
                    delay = max(delay, min(86400, parse_retry_after(header)))
                if response.status not in (200, 400, 404):
                    raise LookupFailed(f"Last.fm HTTP {response.status}")
                data = await response.json(content_type=None)
            if not isinstance(data, dict):
                raise LookupFailed("Invalid Last.fm response")
            if str(data.get("error")) == "6":
                return {}
            if str(data.get("error")) in ("4", "10", "26"):
                delay = max(delay, 3600)
                raise LookupFailed("Check the Last.fm API key")
            if str(data.get("error")) == "29":
                raise LookupFailed("Last.fm rate limited")
            if response.status != 200 or not isinstance(data.get(kind), dict):
                raise LookupFailed("Last.fm unavailable or rate limited")
            return dict(data[kind])
        except (aiohttp.ClientError, ValueError, TimeoutError, LookupFailed) as err:
            self.pause_until = time.monotonic() + delay
            reason = str(err) if isinstance(err, LookupFailed) else "Last.fm request failed"
            raise LookupFailed(reason, delay) from None

    async def lookup(self, track: Track) -> Match:
        if not track.artists or not track.name.strip():
            return Match("", "Missing title or artist")
        artist = track.artists[0].name
        title = track.name + (f" - {track.version}" if track.version else "")
        if not normal(artist) or not normal(title):
            return Match("", "Ambiguous artist or title")
        result = await self.fetch("track", artist, title)
        credit = result.get("artist")
        if (
            not isinstance(credit, dict)
            or normal(str(credit.get("name", ""))) != normal(artist)
            or normal(str(result.get("name", ""))) != normal(title)
        ):
            return Match("", "No exact Last.fm artist and title match")
        tags = families(result.get("toptags"))
        if not tags:
            return Match("", "No recognized Last.fm track genre")
        mbid = result.get("mbid")
        if track.mbid and mbid:
            if track.mbid != mbid:
                return Match("", "Recording identifiers disagree")
            return Match(tags[0], "Last.fm track tag and matching MusicBrainz recording ID")
        album = track.album
        release = result.get("album")
        if (
            not album
            or not normal(album.name)
            or not isinstance(release, dict)
            or normal(str(release.get("title", ""))) != normal(album.name)
        ):
            return Match("", "No matching recording ID or release")
        details = await self.fetch("album", artist, album.name)
        if normal(str(details.get("artist", ""))) != normal(artist) or normal(
            str(details.get("name", ""))
        ) != normal(album.name):
            return Match("", "Last.fm album credit differs")
        album_tags = families(details.get("tags"))
        if tags[0] in album_tags[:2]:
            return Match(tags[0], "Last.fm track and matching album agree")
        return Match("", "Track and album genres disagree or lack evidence")
