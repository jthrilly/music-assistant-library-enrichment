# Version 0.2.0 · 26 December 2026

The same 13 tests passed on Python 3.14 against Music Assistant 2.11.1, 2.11.2 and a development checkout with the [recording genre change](https://github.com/jthrilly/server/commit/abea5f66bc0b9c54970472397ab101f9bac2fa12). Each run had 11 aiohttp application-key warnings from Music Assistant's webserver helper. Ruff and strict mypy passed for the provider and index builder.

## Coverage

| Area | Checks |
|---|---|
| Native metadata provider | Registration, artist, album and track callbacks, persistence through the server's track refresh path with other providers stubbed |
| Offline data | Recording genres nested in releases, standalone recordings, release groups, exact identifiers, sparse data, atomic rebuild, rejected index versions, optional Home Assistant media path |
| Local updates | Existing tags, album dates and labels, repeat runs, existing mappings and exclusions, opt-in inference, multiple artists, exact recording priority, a new track on sync, cleanup on unload |
| Report | Six media types, active library membership, deduplication, pagination, escaped text, access methods and retired actions |

The tests use synthetic library records and small generated JSON files. Music Assistant runs on loopback with external DNS disabled. The real MusicBrainz dumps, production library, Marketplace install and resulting coverage have not been tested.

## Upgrade rehearsal

Separate Music Assistant 2.11.2 test instances started with the v0.1.0 and v0.1.2 provider folders. Each then started twice with the v0.2.0 folder using the same data. The original instance ID and test artist survived. Both the saved configuration and loaded provider reported the metadata type. The retired task and online client were absent. The v0.1.0 queue database was byte-for-byte unchanged.
