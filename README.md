# Spool providers

The catalogue Spool installs providers from. Spool reads two files from this repository's GitHub Pages
site, <https://spool-player.github.io/spool-providers/>:

- `official.json`: first-party providers, checked at every launch
- `index.json`: everything, read when someone browses community providers or has one installed

Each entry pins the newest release that all format-3 hosts can read. Spool checks the downloaded
archive against the selected release's SHA-256 before installing it.

The official catalogue includes Jellyfin, Emby, Plex and Stremio. Each provider keeps its
protocol and screens in its own repository under `spool-player`. Jellyfin, Emby and Plex
are MPL-2.0; the new Stremio provider is original 0BSD code, with no bundled torrent engine.

## Publishing a provider

1. Build and release your provider (see the SDK in
   [spool-player/spool](https://github.com/spool-player/spool/tree/master/sdk), or start from
   [spool-provider-example](https://github.com/spool-player/spool-provider-example)). New releases
   carry a `.szo` package and its `spool-provider.json`:

   ```
   python3 sdk/spool-provider.py build . --output dist/<id>-<version>.szo
   python3 sdk/spool-provider.py feed dist/<id>-<version>.szo --url <where the release serves it>
   ```

   Package URLs must use HTTPS; their filenames are opaque. Both existing `.tar.zst`
   URLs and `.szo` or extensionless URLs are accepted. The downloaded bytes,
   size, SHA-256, format-3 manifest and package contents—not the URL suffix—determine
   package validity.

2. Open a pull request here adding `providers/<id>.json` with that `spool-provider.json` and
   the required curated boolean `appleAppStore`. Existing reviewed providers are `true`;
   Stremio is `false` and is excluded from Apple App Store builds. The flag is catalogue policy,
   not provider-controlled feed metadata: release bumps preserve it, and both generated
   catalogues include it unchanged. App Store consumers include only explicit `true`.
   The check downloads the package, compares it with the entry and runs the validation Spool runs
   before installing. A maintainer reviews the code.

3. For each new version, open a pull request updating the same file.

Until then, anyone can already install it in Spool from a link to its repository (Settings →
Providers → Add from a link), and it will be kept up to date from its releases.

IDs starting with `spool.` are reserved for first-party providers listed in `official.txt`. The store
checks their release feeds every six hours and on `provider-released` dispatches.

## Releases that require a newer Spool

Spool 0.9.1 introduced format 3. A package that requires a later capability belongs in the entry's
`releases` array. For example, Jellyfin and Emby releases that require Live TV keep their previous
archive at the top level for Spool through 0.11. From 0.12, Spool selects the highest version
whose `requires` it understands. A later release usable by every host can replace both.

The store derives `requires` from the verified manifest's `capabilities`. It ignores
`optionalCapabilities` when deciding who can install a package. When updating the SDK, add any
new required capability names and their first host version to `SINCE` in `tools/store.py`.
For a reviewed entry, put `version`, `url`, `sha256`, `size` and the sorted `requires` names
in each release. Keep the same provider ID, name and Apple approval. Spool reads up to 16 releases.

## Maintaining

```
python3 tools/store.py check            # every entry: download, verify, validate
python3 tools/store.py bump             # first-party entries to their latest releases
python3 tools/store.py site _site       # strict build for review and pushes to main
python3 tools/store.py bump _site       # refresh and build for scheduled publication
```

During a refresh, a failed feed or package keeps its previous pin. If a pinned archive is
unreachable, its catalogue row can still appear without an icon. The tool reports each failure on
stderr and exits with status 2 after writing both catalogues. Pages deploys the complete site before
the workflow reports failure. Other build errors stop deployment. Run `python3 tests/store_test.py`
for the offline catalogue checks.

`sdk/spool-provider.py` is Spool's own validator, copied from spool-player/spool at the revision in
`sdk/REVISION`. Needs Python 3.14 or the `zstd` command.

## Current provider contract

The catalogue and validator use numeric `format: 3`, without a separate `api`
field or extension-major negotiation. The reviewed versions are recorded in `providers/*.json`.

Release metadata must come from the actual uploaded archive; preserve the
reviewed `appleAppStore` flag when updating an entry. Stremio remains `false`.
Run `store.py check` before deployment. The host's bundled-provider lock uses
the same published archive bytes and SHA-256 pins.
