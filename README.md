# Library Enrichment

A read-only genre coverage report for the local Music Assistant library. Version 0.1.2 replaces the background enrichment worker with an on-demand dashboard. Music Assistant decides when to fetch metadata and scan genre mappings.

## Open the report

When the [community catalog](https://github.com/music-assistant/community-catalog) offers version 0.1.2 or later for your server, enable it as an administrator and open **Settings → Marketplace**. Search for **Library Enrichment**. Update your existing installation in place, or add it once on a new server.

Open **Library enrichment** in the sidebar with a system management account. Reload the page to see changes after Music Assistant syncs or you edit a genre. No API key or configuration is needed.

## Read the results

- **Track mapping** counts imported tracks with at least one active genre mapping on the track. The percentage uses all imported library tracks as the denominator.
- **Album only** counts tracks with no track mapping and a mapped genre on at least one linked album. Music Assistant can use album genres when filtering a playlist.
- **Neither** counts tracks without a mapping on the track or its albums.
- **Tracks without a track mapping** shows the artist, title, version, available album genres and whether any track genre exclusions exist. Review these in Music Assistant’s genre editor. An album genre is context for a decision, never an automatic edit.
- **Library overview** counts distinct imported tracks, artists, albums, playlists, audiobooks and podcasts, plus the number with a mapping on the item itself.

Items linked to multiple music sources count once. A playlist entry counts as a library track only if it has been imported. Raw tags may exist before a genre mapping is available. The report excludes globally excluded genres.

## Privacy and upgrades

Opening a page runs one local summary query and, when needed, one local query for up to 50 review rows. The server renders the report without scripts, external images or tracking. The plugin makes no online requests, registers no background work, starts no scans, and writes no mappings or library metadata.

Versions 0.1.0 and 0.1.1 used an online worker. Avoid running these versions. The [catalog maintainer explained the withdrawal](https://github.com/music-assistant/community-catalog/pull/291#issuecomment-8042372427). Version 0.1.2 removes that worker, all refresh actions and the Last.fm integration. On upgrade the old **Enrich library metadata** task disappears. Music Assistant’s own tasks continue independently. Existing genre mappings remain in the library. The plugin leaves any old queue file in the server’s data directory untouched and never reads it. Previously saved provider options, including any key, are no longer used.

## Development

Use a separate development instance with Python 3.14, Git, [uv](https://docs.astral.sh/uv/) and the [Music Assistant server prerequisites](https://github.com/music-assistant/server). The development dependency is pinned to 2.11.1. See [test results](TESTING.md) for the other tested version.

```sh
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy library_enrichment
uv run pytest -q
sh run-dev.sh
```

The script uses a separate local `.data` directory. Run it on a trusted network with the server ports free. Complete setup at the printed address, add a test source and add Library Enrichment from the development server’s Marketplace. Never point a development server at a live database.

The report uses Music Assistant’s local database schema. Please [report compatibility problems](https://github.com/jthrilly/music-assistant-library-enrichment/issues) with your server version and redacted errors. Keep library details and temporary dashboard URLs private.

## License

[MIT](LICENSE) · Copyright © 2026 Joshua Melville.
