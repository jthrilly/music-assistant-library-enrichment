# Version 0.1.2 · 26 December 2026

All four integration tests passed separately against Music Assistant 2.11.1 and 2.11.2 on Python 3.14.10. These tests replace the retired worker and Last.fm suites. They run Music Assistant’s local test server with temporary data and external DNS disabled.

| Test | What it verifies |
|---|---|
| Read-only report | All six media types, exclusion of lookup-only records, two local queries for a populated review page, no plugin scheduler or metadata calls, only native MusicBrainz and genre jobs queued on sync |
| Album and track mappings | Album-only coverage, track exclusions, direct mappings taking precedence and a refreshed page reflecting edits |
| Empty library and invalid requests | Empty state, page validation, rejection of writes and retired actions |
| Multiple sources and pagination | One count per imported track, 50-row pages, bounded navigation and HTML escaping |

## Upgrade rehearsal

A separate smoke test started the 2.11.2 test server with the v0.1.0 provider folder from commit `ab051e9`, a synthetic library item, test options and a placeholder key. It confirmed the old task was registered, stopped that server, and started the same test data with the v0.1.2 provider folder. The same instance loaded, the report counted the original item, the old task was absent, and the previous queue database was byte-for-byte unchanged. This exercised provider loading and persisted data, not Marketplace delivery.

Ruff and strict mypy passed. Each integration run produced four aiohttp application-key warnings from Music Assistant’s webserver helper.
