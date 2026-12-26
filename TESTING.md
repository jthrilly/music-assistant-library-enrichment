# Version 0.1.1 · 26 December 2026

All 37 tests passed separately against Music Assistant 2.11.1 and 2.11.2 on Python 3.14.10. The 2.11.2 run used server commit `6691ebbcabdc413fbf8d34ccc45007a7f5794fc2`, models 1.1.264.post1 and frontend 2.17.405.post2. Both runs used disposable loopback servers. Seven warnings per run came from the server web helper’s use of an aiohttp application key.

The added tests cover provider cooldown checks, rate limits across a provider reload, wrapped wait instructions, timeout isolation, retry ordering, genre rechecks, batch duration and Last.fm HTTP and JSON errors. Last.fm responses and provider limits were simulated. The tests make no requests against a live account. Ruff lint, formatting and strict mypy passed.

# Test record · 24 December 2026

The development build passed 27 tests on macOS arm64 with Python 3.14.10. The server came from Music Assistant tag `2.11.1` at commit `a94178f4a6bf5df58244fea618fc6e459e044150`, with music-assistant-models 1.1.264. The tests used disposable databases, loopback listeners, simulated responses and no personal library data.

| Check | Result |
|---|---|
| Six server integration tests | Passed |
| Matching, persistence and reporting tests | 21 passed |
| Strict mypy on five plugin modules | Passed |
| Ruff lint and formatting | Passed |

The server fixture loaded the provider folder, discovered imported items across the six media types, ignored an out-of-library record, processed a later addition, and avoided repeat processing. A managed task used the real Music Assistant metadata controller with a simulated source and saved a mood and a genre. The native genre scanner then made the genre filterable.

Additional tests covered existing and excluded mappings, a manual edit during lookup, global exclusions, suggestion mode, forced refresh batches, queue recovery, retries, cancellation, HTML escaping, pagination, and secure configuration persistence through reload and removal. Last.fm lookups were simulated. No live Last.fm API key, production library or Home Assistant installation was used.

The server web fixture issued an aiohttp NotAppKeyWarning once per server start. It originates in Music Assistant's webserver helper. No test failed.
