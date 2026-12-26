from unittest.mock import AsyncMock, MagicMock

import pytest
from music_assistant_models.media_items import Album, Artist, Track, UniqueList

from library_enrichment.lastfm import LastFM, LookupFailed, families

MBID = "a67efa9c-a8d5-40d2-a797-c39847c42dd7"


def recording():
    artist = Artist(item_id="1", provider="library", name="Example", provider_mappings=set())
    album = Album(item_id="2", provider="library", name="Record", provider_mappings=set())
    return Track(
        item_id="3",
        provider="library",
        name="Once",
        artists=UniqueList([artist]),
        album=album,
        provider_mappings=set(),
    )


def info():
    return {
        "artist": {"name": "Example"},
        "name": "Once",
        "album": {"title": "Record"},
        "toptags": {"tag": [{"name": "favourites"}, {"name": "post-rock"}]},
    }


async def test_recording_tag():
    t = recording()
    t.mbid = MBID
    client = LastFM(MagicMock(), "test")
    client.fetch = AsyncMock(return_value={**info(), "mbid": MBID})
    assert (await client.lookup(t)).genre == "Rock"
    client.fetch.assert_awaited_once()


@pytest.mark.parametrize(
    "change",
    [
        {"artist": {"name": "An Example"}},
        {"name": "Once (Live)"},
        {"mbid": "different"},
        {"album": {"title": "Unrelated"}},
        {"toptags": {"tag": [{"name": "seen live"}]}},
        {"artist": None},
    ],
)
async def test_ambiguous_identity(change):
    client = LastFM(MagicMock(), "test")
    t = recording()
    t.mbid = MBID
    client.fetch = AsyncMock(return_value={**info(), **change})
    assert not (await client.lookup(t)).genre


@pytest.mark.parametrize(
    ("tag", "artist", "expect"),
    [("indie rock", "Example", "Rock"), ("techno", "Example", ""), ("rock", "Namesake", "")],
)
async def test_album_check(tag, artist, expect):
    client = LastFM(MagicMock(), "test")
    client.fetch = AsyncMock(
        side_effect=[info(), {"artist": artist, "name": "Record", "tags": {"tag": [{"name": tag}]}}]
    )
    assert (await client.lookup(recording())).genre == expect


async def test_version_preserved():
    t = recording()
    t.version = "Radio edit"
    client = LastFM(MagicMock(), "test")
    client.fetch = AsyncMock(return_value=info())
    assert not (await client.lookup(t)).genre
    client.fetch.assert_awaited_once_with("track", "Example", "Once - Radio edit")


def test_normalization():
    assert families(
        {"tag": [{"name": "hip-hop"}, {"name": "R&B"}, {"name": "germany"}, {"name": "2024"}]}
    ) == ["Hip Hop", "R&B"]
    assert families({"tag": {"name": "modern classical"}}) == ["modern classical"]
    assert not families(None)


async def test_rate_limit_does_not_log_key_or_continue():
    session = MagicMock()
    reply = session.get.return_value.__aenter__.return_value
    reply.status = 429
    reply.headers = {"Retry-After": "1800"}
    client = LastFM(session, "not-a-real-key")
    with pytest.raises(LookupFailed, match="HTTP 429") as err:
        await client.lookup(recording())
    assert "not-a-real-key" not in str(err.value)
    assert err.value.delay == 1800
    with pytest.raises(LookupFailed, match="paused"):
        await client.lookup(recording())
    session.get.assert_called_once()
    assert session.get.call_args.kwargs["allow_redirects"] is False


async def test_missing_track_is_not_a_service_outage():
    session = MagicMock()
    reply = session.get.return_value.__aenter__.return_value
    reply.status = 404
    reply.headers = {}
    reply.json.return_value = {"error": 6}
    client = LastFM(session, "test")
    assert not (await client.lookup(recording())).genre
    assert client.pause_until == 0


@pytest.mark.parametrize(("error", "delay"), [(29, 300), ("29", 300), (10, 3600)])
async def test_lastfm_json_failure_cooldown(error, delay):
    session = MagicMock()
    reply = session.get.return_value.__aenter__.return_value
    reply.status = 200
    reply.headers = {}
    reply.json.return_value = {"error": error, "message": "secret"}
    client = LastFM(session, "secret")
    with pytest.raises(LookupFailed) as exc:
        await client.lookup(recording())
    assert exc.value.delay == delay
    assert "secret" not in str(exc.value)
