#!/usr/bin/env python3
"""The Spool provider store.

  store.py check [providers/<id>.json ...]   download, verify and validate entries (all by default)
  store.py bump [OUT]                        refresh first-party entries and optionally build the site
  store.py site OUT                          write OUT/official.json, OUT/index.json and OUT/icons/

An entry is the feed entry a provider publishes with each release
(spool-provider.py feed): id, name, version, format, url, size, sha256 and
optionally summary, publisher and homepage. First-party entries
(official.txt) also name the `feed` they are kept current from.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import pathlib
import re
import sys
import tempfile
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("spool_provider", ROOT / "sdk/spool-provider.py")
sdk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sdk)

REQUIRED = ("id", "name", "version", "format", "url", "size", "sha256", "appleAppStore")
OPTIONAL = ("summary", "publisher", "homepage", "feed")
LISTED = REQUIRED + ("summary", "publisher", "homepage", "releases")
RELEASE = ("version", "url", "size", "sha256")
# Format 3 started in Spool 0.9.1. Only list required capabilities added since then.
SINCE = {"liveTv": "0.12.0"}
MAX_RELEASES = 16  # ProviderStore::newestRelease only reads this many.
ICON_TYPES = {".svg": "image/svg+xml", ".png": "image/png"}


def fail(message: str):
    raise SystemExit(f"store: {message}")


def official() -> set[str]:
    lines = (ROOT / "official.txt").read_text().splitlines()
    return {line.strip() for line in lines if line.strip() and not line.startswith("#")}


def entries() -> dict[str, dict]:
    return {path.stem: json.loads(path.read_text()) for path in sorted((ROOT / "providers").glob("*.json"))}


def fetch(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "spool-providers"})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        fail(f"{url} is larger than {limit} bytes")
    return data


def version_key(version: str):
    core, _, pre = version.partition("-")
    return [int(part) for part in core.split(".")], pre == "", pre


def check_package(entry: dict, name: str | None = None) -> tuple[dict, dict[str, bytes]]:
    """Validates the entry itself, then the package it points at."""
    missing = [key for key in REQUIRED if key not in entry]
    unknown = [key for key in entry if key not in REQUIRED + OPTIONAL]
    if missing or unknown:
        fail(f"{name or entry.get('id')}: missing {missing}, unknown {unknown}")
    if name is not None and name != entry["id"]:
        fail(f"providers/{name}.json holds {entry['id']}; name the file after the id")
    if type(entry["appleAppStore"]) is not bool:
        fail(f"{entry['id']}: appleAppStore must be a boolean")
    if entry["id"].startswith("spool.") and entry["id"] not in official():
        fail(f"{entry['id']}: the spool. prefix is for first-party providers")
    if type(entry["format"]) is not int or entry["format"] != 3:
        fail(f"{entry['id']}: package format must be 3")
    if not re.fullmatch(r"https://[^\s]+", entry["url"]):
        fail(f"{entry['id']}: url must be an https link")
    if not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
        fail(f"{entry['id']}: sha256 must be 64 lowercase hex digits")
    archive = fetch(entry["url"], sdk.MAX_ARCHIVE)
    if len(archive) != entry["size"] or hashlib.sha256(archive).hexdigest() != entry["sha256"]:
        fail(f"{entry['id']}: the download does not match its size and sha256")
    with tempfile.NamedTemporaryFile(suffix=".tar.zst") as file:
        file.write(archive)
        file.flush()
        manifest, files = sdk.read(pathlib.Path(file.name))
    for key in ("id", "name", "version", "format"):
        if manifest.get(key) != entry[key]:
            fail(f"{entry['id']}: entry {key} {entry[key]!r} differs from the package's {manifest.get(key)!r}")
    return manifest, files


def requirements(manifest: dict) -> list[str]:
    return sorted(cap for cap in manifest["capabilities"] if cap in SINCE)


def check_entry(entry: dict, name: str | None = None) -> tuple[dict, dict[str, bytes]]:
    base = entry.copy()
    releases = base.pop("releases", [])
    manifest, files = check_package(base, name)
    if requirements(manifest):
        fail(f"{base['id']}: a package needing a newer host belongs in releases")
    if not isinstance(releases, list) or len(releases) > MAX_RELEASES:
        fail(f"{base['id']}: expected at most {MAX_RELEASES} releases")
    for release in releases:
        if not isinstance(release, dict) or release.keys() != {*RELEASE, "requires"}:
            fail(f"{base['id']}: invalid release fields")
        candidate = {**base, **{key: release[key] for key in RELEASE}}
        newer, _ = check_package(candidate, name)
        if not release["requires"] or release["requires"] != requirements(newer):
            fail(f"{base['id']}: release requirements differ from its manifest")
        if version_key(release["version"]) <= version_key(base["version"]):
            fail(f"{base['id']}: release must be newer than the base package")
    return manifest, files


def check(paths: list[str]) -> None:
    known = entries()
    targets = [pathlib.Path(path).stem for path in paths] if paths else list(known)
    for name in targets:
        if name not in known:
            print(f"{name}: removed")
            continue
        manifest, _ = check_entry(known[name], name)
        print(f"{name} {manifest['version']} ok")


def updated_entry(name: str, entry: dict) -> dict | None:
    feed = json.loads(fetch(entry["feed"], 64 * 1024))
    if not isinstance(feed, dict) or feed.get("id") != name:
        fail("feed does not identify this provider")
    if not isinstance(feed.get("version"), str) or not sdk.VERSION.fullmatch(feed["version"]):
        fail("invalid feed version")
    version = version_key(feed["version"])
    previous = entry.get("releases", [])
    if version <= version_key(entry["version"]) or any(version == version_key(r["version"]) for r in previous):
        return None
    latest = {key: feed[key] for key in REQUIRED + OPTIONAL if key in feed}
    # Only the curator sets the feed and approval. Derive gates from the verified package.
    latest.update(feed=entry["feed"], appleAppStore=entry["appleAppStore"])
    manifest, _ = check_package(latest, name)
    needs = requirements(manifest)
    # A newer release available to the same hosts supersedes an older one.
    releases = []
    for release in previous:
        if version < version_key(release["version"]):
            if set(release["requires"]).issubset(needs):
                return None
        elif set(needs).issubset(release["requires"]):
            continue
        releases.append(release)
    if (needs or releases) and latest["name"] != entry["name"]:
        fail("gated releases must share the base package name")
    if needs:
        release = {key: latest[key] for key in RELEASE}
        release["requires"] = needs
        releases.append(release)
        latest = entry.copy()
    if len(releases) > MAX_RELEASES:
        fail("too many distinct release requirements")
    if releases:
        latest["releases"] = releases
    return latest


def write_json(path: pathlib.Path, value: dict) -> None:
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def failure(name: str, error: BaseException) -> str:
    reason = str(error).removeprefix("store: ").removeprefix(f"{name}: ")
    return f"{name}: {reason}"


def bump(out: pathlib.Path | None = None) -> None:
    failures = []
    first_party = official()
    for name, entry in entries().items():
        if name not in first_party or not entry.get("feed"):
            continue
        try:
            updated = updated_entry(name, entry)
        except (Exception, SystemExit) as error:
            failures.append(failure(name, error))
            continue
        if updated:
            write_json(ROOT / "providers" / f"{name}.json", updated)
            version = updated["version"]
            if version == entry["version"]:
                version = updated["releases"][-1]["version"]
            print(f"{name} -> {version}")
    if out is not None:
        site(out, failures)
    if failures:
        for error in failures:
            print(f"store: {error}", file=sys.stderr)
        raise SystemExit(2)  # A completed refresh with provider failures, distinct from a failed build.


def site(out: pathlib.Path, failures: list[str] | None = None) -> None:
    first_party = official()
    (out / "icons").mkdir(parents=True, exist_ok=True)
    listed = []
    for name, entry in entries().items():
        try:
            manifest, files = check_entry(entry, name)
        except (Exception, SystemExit) as error:
            if failures is None:
                raise
            # Refreshes can still list the reviewed pin when its archive is offline.
            # A PR or a push must pass full validation before it can publish.
            failures.append(failure(name, error))
            manifest, files = {}, {}
        row = {key: entry[key] for key in LISTED if key in entry}
        row["official"] = name in first_party
        icon = manifest.get("icon", "")
        suffix = pathlib.PurePosixPath(icon).suffix.lower()
        if icon in files and suffix in ICON_TYPES:
            (out / "icons" / f"{name}{suffix}").write_bytes(files[icon])
            row["icon"] = f"icons/{name}{suffix}"
        listed.append(row)
    listed.sort(key=lambda row: (not row["official"], row["name"].casefold()))
    write_json(out / "index.json", {"format": 1, "providers": listed})
    write_json(out / "official.json", {"format": 1, "providers": [row for row in listed if row["official"]]})
    (out / "index.html").write_text(
        "<!doctype html><meta charset=utf-8><title>Spool providers</title>"
        "<p>This is the catalogue Spool reads. See "
        "<a href=https://github.com/spool-player/spool-providers>spool-player/spool-providers</a>.\n")
    print(f"{len(listed)} providers, {sum(row['official'] for row in listed)} official", file=sys.stderr)


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("check", "bump", "site"):
        fail(__doc__ or "usage: store.py check|bump|site")
    if sys.argv[1] == "check":
        check(sys.argv[2:])
    elif sys.argv[1] == "bump":
        if len(sys.argv) > 3:
            fail("bump takes at most one output directory")
        bump(pathlib.Path(sys.argv[2]) if len(sys.argv) == 3 else None)
    else:
        if len(sys.argv) != 3:
            fail("site needs an output directory")
        site(pathlib.Path(sys.argv[2]))


if __name__ == "__main__":
    main()
