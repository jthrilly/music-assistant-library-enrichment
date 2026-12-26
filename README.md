# Library Enrichment

Version 0.2.0 is a development build of a local [Music Assistant metadata provider](https://contributors.music-assistant.io/providers/other-providers/). It fills missing genres for tracks, albums and artists across music sources. It also fills missing album labels and complete release dates. Music Assistant handles online lookups. This provider has no web client, API key, paid service or scheduled refresh queue.

## Choose how to fill gaps

- **Exact matches.** Install a local MusicBrainz index using the instructions below. During Music Assistant's normal metadata updates the provider returns missing values for matching MusicBrainz IDs. Tracks use recording IDs. Albums use release and release group IDs for genres and the specific release for date and label. Artists use artist IDs. A name or ISRC alone is insufficient.
- **Apply local matches after sync.** Turn this on to update existing library items when the provider loads and after each completed library sync. It also maps existing genre tags that lack a mapping, even without an index. The provider reads the local library in batches of 100 and uses Music Assistant's metadata and genre controllers to save changes. It never queues a metadata refresh. Overlapping sync notifications share one worker.
- **Infer missing track genres.** Enable this separately to use a direct genre shared by the track's single album and every credited artist when no exact track genre is available. Genres derived from other tracks are ineligible. An album tagged Rock and Jazz and an artist tagged Jazz yield Jazz. This estimate can be wrong. It works during normal metadata updates and the optional after-sync pass without an index.

All switches default to off. With no index and no switches enabled, only the coverage report is useful. For an offline trial without a dump, start with **Apply local matches after sync** and review coverage before enabling inference. On Music Assistant 2.11, the server gates normal track and album metadata callbacks on its online metadata setting. The optional local pass works independently.

Back up the library before testing. The provider leaves populated fields, existing genre mappings and per-item genre exclusions alone. Music Assistant resolves aliases and global exclusions. Local changes persist after disabling the provider. An inferred genre becomes an ordinary genre and a later exact match will not automatically replace it. The provider does not keep an undo log. Review or correct individual results in Music Assistant's genre editor.

## Build the optional index

Use a computer with sufficient free disk space and Python 3.14. Obtain the relevant [MusicBrainz JSON dumps](https://musicbrainz.org/doc/Development/JSON_Data_Dumps) separately and extract their `mbdump` files. The release dump can be many gigabytes. It includes recordings on releases, while the recording dump covers standalone recordings. Only explicit genre entries are imported. The builder ignores free-form tags and skips partial dates and ambiguous labels.

```sh
python3 tools/build_index.py library_enrichment.sqlite3 \
  --release mbdump/release --recording mbdump/recording \
  --artist mbdump/artist --release-group mbdump/release-group
```

Each input flag is optional. Pass at least one extracted JSON-lines file. The builder streams one entity at a time, reports row counts and replaces the destination only on success. Verify the recording count before relying on the index for track coverage. No MusicBrainz data is bundled. See [MusicBrainz data licenses](https://musicbrainz.org/doc/About/Data_License) and the COPYING files in your dumps.

- On a standalone server, place `library_enrichment.sqlite3` in Music Assistant's data directory.
- In the [Home Assistant app](https://github.com/music-assistant/home-assistant-addon/blob/main/music_assistant/config.yaml), place it in the media directory as `/media/library_enrichment.sqlite3` and enable **Read the index from Home Assistant media**.

Only use a file you built from trusted inputs. The provider opens the file read-only. To update it, disable the provider, replace the file and enable the provider again.

## Review coverage

Open **Library enrichment** in the sidebar as a system administrator. The page shows the local pass status, index presence and track mapping coverage. Each imported item counts once across providers. **Album only** means that an album has a mapping and its track has none. Review the paginated list to see unmapped tracks, album context and exclusions. Playlists, audiobooks and podcasts are counted for reporting only.

## Development and upgrades

This branch supersedes the report-only v0.1.2 design. It keeps the `library_enrichment` domain. When an existing instance loads, its saved provider type changes from plugin to metadata. Legacy queue files and credentials are unused. Old online worker options do not enable local writes. A Marketplace listing or upgrade path has not been confirmed for this build.

Use a separate development instance with Python 3.14, Git, [uv](https://docs.astral.sh/uv/) and [Music Assistant's server prerequisites](https://github.com/music-assistant/server). The development dependency is pinned to 2.11.1. See [test results](TESTING.md).

```sh
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy library_enrichment tools/build_index.py
uv run pytest -q
sh run-dev.sh
```

The script uses a separate local `.data` directory. Run it on a trusted network with the server ports free. Complete setup at the printed address and add Library Enrichment from the development server's Marketplace. Never point a development server at a live database. Please [report compatibility problems](https://github.com/jthrilly/music-assistant-library-enrichment/issues) with the server version and redacted errors.

## License

[MIT](LICENSE) · Copyright © 2026 Joshua Melville.
