import json
import sqlite3
from uuid import uuid4

import pytest

from library_enrichment.offline import lookup
from tools.build_index import build


def test_sparse_dump_and_invalid_rebuild(tmp_path):
    release, group, song = (str(uuid4()) for _ in range(3))
    source = tmp_path / "release"
    output = tmp_path / "offline index.sqlite3"
    source.write_text(
        json.dumps(
            {
                "id": release,
                "date": "2021-05",
                "label-info": [{"label": None}],
                "release-group": {"id": group, "genres": [{"name": "jazz"}]},
                "media": [
                    {
                        "tracks": [
                            {
                                "recording": {
                                    "id": song,
                                    "tags": [{"name": "folk"}],
                                    "genres": [{"name": "pop", "count": 0}],
                                }
                            }
                        ]
                    }
                ],
            }
        )
    )
    build(output, [("release", source)])
    source.write_text('{"id":"bad input"}')
    with pytest.raises(ValueError):
        build(output, [("release", source)])
    result = lookup(output, {("release", release), ("release-group", group), ("recording", song)})
    assert list(result) == [("release-group", group)]
    assert result[("release-group", group)].genres == {"jazz"}


def test_missing_and_incompatible_index(tmp_path):
    path = tmp_path / "local.sqlite3"
    keys = {("recording", str(uuid4()))}
    assert lookup(path, keys) == {}
    assert not path.exists()
    sqlite3.connect(path).close()
    with pytest.raises(ValueError, match="version"):
        lookup(path, keys)
