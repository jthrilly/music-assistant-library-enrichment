# Library Enrichment

A native Music Assistant plugin for the whole household library. Version 0.1.1 is an alpha release tested with Music Assistant Server 2.11.1 and 2.11.2 on Python 3.14.

## Installation

On a stable server, enable the community catalog as an administrator. Open **Settings → Marketplace**, search for **Library Enrichment** and add it. The standard Home Assistant app cannot install an unlisted provider from a GitHub URL or ZIP file. For updates, use the Marketplace when the new release appears for your server. Updating in place preserves the queue and saved settings.

## What happens after installation

Library Enrichment registers **Enrich library metadata** in Background Tasks. The initial run inventories all configured sources. It processes up to 100 items at a time, alternating media types and prioritizing recent additions within each type. It yields between items after ten minutes and waits at least a minute before continuing a backlog. A slow item may take up to six minutes, including time waiting on Music Assistant’s throttler. An hourly check catches missed changes, and a library sync queues another check after 25 seconds by default.

Music Assistant's native metadata controller handles the actual refresh. The available fields depend on the source, configured metadata providers, and server preferences.

| Library items | Examples of metadata Music Assistant can refresh |
|---|---|
| Artists | Biography, images, genres, artist type and life dates |
| Albums | Artwork, descriptions, release dates, labels, reviews and genres |
| Tracks | Artwork, recording identifiers, mood, style, genres and other provider fields |
| Playlists | Playlist metadata and artwork |
| Audiobooks and podcasts | Provider descriptions, images and other available details |

This includes tracks from Spotify, local files and other music sources. Only items with an in-library provider mapping enter the queue. A playlist entry that has never been imported as a library track stays outside track processing. Radio stations and individual podcast episodes have no independent refresh branch in the [2.11.1 metadata controller](https://github.com/music-assistant/server/blob/2.11.1/music_assistant/controllers/metadata/controller.py#L320-L392).

Native metadata runs without a Last.fm key. It uses whatever providers and online metadata settings you already have enabled. The plugin does not need a separate Music Assistant token, edit Spotify, rewrite tags in local files, or analyze audio. It asks Music Assistant to queue its genre mapping scanner when needed. Scan completion is tracked separately in Background Tasks.

## Try the GitHub build on a development server

In the Music Assistant DEV SERVER app on Home Assistant, set **Provider repository** to `jthrilly/music-assistant-library-enrichment@main`. This app uses the same ports as the regular Music Assistant app. Run it on a separate host or stop the regular app first.

For an isolated Docker trial with a temporary database and a web interface available only on this computer, run the command below and open [local setup](http://127.0.0.1:18095/setup). Stop the container with Control-C to discard the test database. Use only test sources. You can replace `main` with a specific commit.

```sh
docker run --rm --tmpfs /data:exec -p 127.0.0.1:18095:8095 \
  -e PROVIDER_REPO=jthrilly/music-assistant-library-enrichment@main \
  ghcr.io/music-assistant/server:dev
```

After setup, open **Settings → Marketplace** and add **Library Enrichment**. The development image uses the nightly server. For the pinned 2.11.1 environment, follow the local instructions below.

## Try the plugin locally

Use an isolated development instance with its own data. The [official provider guide](https://contributors.music-assistant.io/providers/building-a-provider/) describes local folder loading, the Home Assistant DEV SERVER app, and the community catalog. Local folders require development mode.

1. Clone this repository or unpack the source archive and open the directory containing this README. Use a machine with free Music Assistant ports, ffmpeg 8 or newer, Git and [uv](https://docs.astral.sh/uv/).
2. Run the following commands on macOS or Linux. The initial development dependency download includes the server and can be large.

```sh
uv sync
uv run pytest -q
sh run-dev.sh
```

3. Open the setup address printed by the development server. Complete setup and add a test music source. The server uses a separate local `.data` directory. Never point it at your live settings or database.
4. In Music Assistant, open **Settings → Marketplace**, search for **Library Enrichment**, and add the plugin. Open its settings and select **Enrich library now** to start immediately. Use Background Tasks to track the run.
5. Open **Library enrichment** from the main menu with a system management account. The page shows totals, a paginated review list and the last 30 confirmed genre additions still associated with current items. Reload the page to update it. “Checked” includes recent entries, attempted items and unresolved matches. It does not indicate every field has a value.

If the environment already contains the pinned Music Assistant server, set `MA_PYTHON` to its Python executable before invoking `sh run-dev.sh` to use that interpreter. Stop the development server with Control-C. Development mode can expose a new server on your network. Use it on a trusted network and complete setup promptly.

## Optional Last.fm genre matching

Enable online metadata in Music Assistant and enter your own [Last.fm API key](https://www.last.fm/api/account/create) in the plugin's secure **Last.fm API key** field. Entering a key enables lookups across all music sources, including local tracks. Start with **Apply corroborated genre matches** off. The review page will show suggestions. Turning the option on rechecks unresolved tracks and enables automatic additions. Clearing the key disables the fallback. A key is never required for the normal Music Assistant refresh.

A lookup sends the lead artist and track title, including version, to Last.fm. The plugin compares the returned artist and title, then checks for a matching MusicBrainz recording ID. If the IDs disagree it stops. When an ID is missing it requires a matching release and sends the artist and album title for an album lookup. The leading recognized track genre must also appear among the album's first two recognized genres. Name comparisons normalize Unicode, case, spacing and punctuation. The plugin uses a limited vocabulary of genre families. Artist tags alone are insufficient. Community data can still be incorrect.

The fallback only links a single existing music genre. Before writing, it rechecks the provider identity, artist, track, version, recording ID, album, active sync status and existing tags, mappings and exclusions. It reads the link back before logging success. If you disagree with an addition, remove or exclude it in Music Assistant's genre editor. Use **Recheck unresolved genres** to revisit the review list after changes.

## Controls and storage

- **Items per batch** accepts 1–500. Use a smaller batch on a busy server. Processing is serial and uses Music Assistant's own metadata throttling. Last.fm requests are spaced at least 1.05 seconds apart.
- **Run after library sync** controls the event trigger. The scheduled task remains independent. Disable the background task's schedule to pause automatic checks and continuations. Cancel a running task separately if needed.
- **Refresh recently checked tracks missing genres** enables a forced native refresh of eligible untagged tracks when processed. It is off by default. Use **Recheck unresolved genres** for earlier misses.
- **Force refresh the entire library** is an explicit advanced action. It puts all six media types back in the queue, including recent items. It may take hours. Native providers can replace previously populated metadata according to Music Assistant's merge rules. The default pass respects the server's 90-day freshness interval.
- New work goes ahead of automatic retries. Item failures back off exponentially from 15 minutes to one day with up to two minutes of jitter. A timeout or exhausted native retry pauses that media type for at least 15 minutes. The plugin respects active metadata provider limits before requesting an artist, album or track refresh.
- A reported native rate limit pauses new native refreshes for at least five minutes. Last.fm uses a separate cooldown of at least five minutes, extended to an hour for key errors. Longer server wait instructions are honored up to one day. The dashboard shows active pauses and when retries become eligible. A later sync or active cooldown may delay processing further.
- **Recheck unresolved genres** revisits track reviews and suggestions. Outstanding failures keep their retry times. Music Assistant handles Spotify library sync independently. Its shared client can still encounter limits while enrichment is idle.
- Checkpoints are stored under Music Assistant's data directory in `library_enrichment/queue.sqlite3`. The file includes library labels, ids, provider identity hashes, retry status and a record of genre links. The key stays in Music Assistant's secure settings. Removing the provider deletes the queue and its audit history. It leaves already saved metadata and mappings in the library.

## Verification and distribution

Run `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy library_enrichment` and `uv run pytest -q`. The tests use Music Assistant's loopback test server, synthetic library items and simulated metadata responses. They exercise the real scheduler, metadata persistence, genre controller, scan and plugin loading. No personal export, credentials or live account is needed.

This plugin is listed in the Music Assistant community catalog as an alpha release. Please [report issues](https://github.com/jthrilly/music-assistant-library-enrichment/issues) with the Music Assistant version, reproduction steps and redacted logs. Keep API keys and library exports private. The [community catalog](https://github.com/music-assistant/community-catalog#getting-your-provider-listed) has a separate release and admission process.

## License

[MIT](LICENSE) · Copyright © 2026 Joshua Melville.
