#!/usr/bin/env python3
"""Executable catalogue policy contract using real SDK archives, no live downloads."""
import contextlib
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("store", ROOT / "tools/store.py")
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


class AppleStorePolicy(unittest.TestCase):
    def test_https_packages_bump_and_site_preserve_curated_exclusion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "providers").mkdir()
            (root / "official.txt").write_text("spool.test\n")
            source = root / "source"
            (source / "logic").mkdir(parents=True)
            (source / "logic/provider.mjs").write_text("export function createSource() { return { describe: () => ({}) }; }\n")
            manifest = {"format": 3, "capabilities": [], "id": "spool.test", "name": "Policy test", "version": "1.0.0", "entry": "logic/provider.mjs"}
            (source / "manifest.json").write_text(json.dumps(manifest))
            first = store.sdk.build(source, root / "first.tar.zst")
            entry = store.sdk.feed(first, "https://releases.example/first.tar.zst")
            entry.update(appleAppStore=False, feed="https://releases.example/feed.json")
            manifest["version"] = "1.1.0"
            (source / "manifest.json").write_text(json.dumps(manifest))
            second = store.sdk.build(source, root / "second.tar.zst")
            latest = store.sdk.feed(second, "https://releases.example/second.szo")
            latest["appleAppStore"] = True  # A provider feed cannot override curator policy.
            payloads = {entry["url"]: first.read_bytes(), latest["url"]: second.read_bytes(), entry["feed"]: json.dumps(latest).encode()}
            package_urls = (
                entry["url"],
                "https://releases.example/first.szo",
                "https://releases.example/download/42?asset=package",
            )
            payloads.update({url: payloads[entry["url"]] for url in package_urls})
            with patch.object(store, "ROOT", root), patch.object(store, "fetch", side_effect=lambda url, limit: payloads[url]) as fetch:
                for value in (None, "false", 0, 1):
                    invalid = dict(entry)
                    if value is None:
                        invalid.pop("appleAppStore")
                    else:
                        invalid["appleAppStore"] = value
                    with self.subTest(value=value), self.assertRaises(SystemExit):
                        store.check_entry(invalid, "spool.test")
                fetch.assert_not_called()
                for url in package_urls:
                    candidate = dict(entry, url=url)
                    with self.subTest(url=url):
                        checked, files = store.check_entry(candidate, "spool.test")
                        self.assertEqual(checked["version"], "1.0.0")
                        self.assertIn("logic/provider.mjs", files)
                fetch.reset_mock()
                for url in (
                    "http://releases.example/first.tar.zst",
                    "ftp://releases.example/first.tar.zst",
                    "file:///tmp/first.tar.zst",
                    "wss://releases.example/first.tar.zst",
                    "data:application/octet-stream;base64,eA==",
                ):
                    with self.subTest(url=url), self.assertRaisesRegex(SystemExit, "url must be an https link"):
                        store.check_entry(dict(entry, url=url), "spool.test")
                fetch.assert_not_called()
                path = root / "providers/spool.test.json"
                path.write_text(json.dumps(entry))
                store.bump()
                updated = json.loads(path.read_text())
                self.assertEqual(updated["version"], "1.1.0")
                self.assertIs(updated["appleAppStore"], False)
                self.assertEqual(updated["feed"], entry["feed"])
                store.site(root / "site")
                for name in ("official.json", "index.json"):
                    rows = json.loads((root / "site" / name).read_text())["providers"]
                    self.assertIs(rows[0]["appleAppStore"], False)
                    for key in ("url", "size", "sha256", "format"):
                        self.assertEqual(rows[0][key], latest[key])


class CatalogueRefresh(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.out = self.root / "site"
        (self.root / "providers").mkdir()
        self.source = self.root / "source"
        (self.source / "logic").mkdir(parents=True)
        (self.source / "logic/provider.mjs").write_text("export function createSource() {}\n")
        self.payloads = {}
        self.before = {}
        self.latest = {}
        for name, old, new in (("spool.emby", "0.1.10", "0.1.15"), ("spool.jellyfin", "0.2.15", "0.2.23"),
                               ("spool.plex", "0.2.1", "0.2.6"), ("spool.stremio", "0.2.6", "0.2.7")):
            entry = self.package(name, old)
            entry.update(appleAppStore=name != "spool.stremio", feed=f"https://example.org/{name}/feed")
            self.path(name).write_text(json.dumps(entry))
            self.before[name] = entry
            self.release(name, new, ["liveTv"] if name in ("spool.jellyfin", "spool.emby") else [])
        (self.root / "official.txt").write_text("\n".join(self.before))
        self.enterContext(patch.object(store, "ROOT", self.root))
        self.enterContext(patch.object(store, "fetch", side_effect=self.fetch))

    def path(self, name):
        return self.root / "providers" / f"{name}.json"

    def package(self, name, version, capabilities=(), label=None):
        manifest = dict(format=3, id=name, name=label or name, version=version, entry="logic/provider.mjs",
                        capabilities=capabilities, optionalCapabilities=["searchItemTypes"])
        (self.source / "manifest.json").write_text(json.dumps(manifest))
        archive = store.sdk.build(self.source, self.root / "package.szo")
        entry = store.sdk.feed(archive, f"https://example.org/{name}/{version}.szo")
        self.payloads[entry["url"]] = archive.read_bytes()
        return entry

    def release(self, name, version, capabilities, label=None):
        latest = self.package(name, version, capabilities, label)
        self.latest[name] = latest
        # Feeds cannot supply catalogue gates, change approvals or inject additional releases.
        feed = dict(latest, appleAppStore=True, requires=["unknown"], releases=[{}])
        self.payloads[self.before[name]["feed"]] = json.dumps(feed).encode()

    def fetch(self, url, limit):
        if url not in self.payloads:
            raise OSError("offline")
        return self.payloads[url]

    def rows(self):
        official = (self.out / "official.json").read_bytes()
        self.assertEqual(official, (self.out / "index.json").read_bytes())
        return {row["id"]: row for row in json.loads(official)["providers"]}

    def test_refresh_both_catalogues_and_repeat(self):
        store.bump(self.out)
        rows = self.rows()
        self.assertEqual(rows.keys(), self.before.keys())
        for name, old in self.before.items():
            row = rows[name]
            self.assertIs(row["appleAppStore"], old["appleAppStore"])
            self.assertNotIn("feed", row)
            if name in ("spool.emby", "spool.jellyfin"):
                self.assertEqual(row["releases"][0]["requires"], ["liveTv"])
                for key in ("version", "url", "size", "sha256"):
                    self.assertEqual(row[key], old[key])
                row, = row["releases"]
            else:
                self.assertNotIn("releases", row)
            for key in ("version", "url", "size", "sha256"):
                self.assertEqual(row[key], self.latest[name][key])
        snapshot = {p: p.read_bytes() for p in self.root.rglob("*.json")}
        with contextlib.redirect_stdout(io.StringIO()) as changes:
            store.bump(self.out)
        self.assertEqual(changes.getvalue(), "")
        self.assertEqual(snapshot, {p: p.read_bytes() for p in self.root.rglob("*.json")})

    def test_failed_sources_keep_their_pins_and_later_sources_publish(self):
        bad = "spool.jellyfin"
        old = self.path(bad).read_bytes()
        self.payloads[self.latest[bad]["url"]] = b"corrupt"
        del self.payloads[self.before["spool.plex"]["feed"]]
        with contextlib.redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as result:
            store.bump(self.out)
        self.assertEqual(result.exception.code, 2)
        self.assertRegex(errors.getvalue(), "spool.jellyfin.*sha256")
        self.assertRegex(errors.getvalue(), "spool.plex.*offline")
        self.assertEqual(self.path(bad).read_bytes(), old)
        rows = self.rows()
        self.assertEqual(rows[bad]["version"], "0.2.15")
        self.assertNotIn("releases", rows[bad])
        self.assertEqual(rows["spool.plex"]["version"], "0.2.1")
        self.assertEqual(rows["spool.emby"]["releases"][0]["version"], "0.1.15")
        self.assertEqual(rows["spool.stremio"]["version"], "0.2.7")

    def test_gated_release_cannot_change_the_shared_name(self):
        name = "spool.emby"
        self.release(name, "0.1.16", ["liveTv"], label="Renamed")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            store.bump(self.out)
        self.assertEqual(store.entries()[name], self.before[name])
        self.assertNotIn("releases", self.rows()[name])

    def test_unreachable_pin_survives_refresh_but_fails_review(self):
        name = "spool.jellyfin"
        del self.payloads[self.before[name]["url"]]
        with self.assertRaisesRegex(OSError, "offline"):
            store.site(self.out)
        with contextlib.redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as result:
            store.bump(self.out)
        self.assertEqual(result.exception.code, 2)
        self.assertRegex(errors.getvalue(), "spool.jellyfin.*offline")
        self.assertEqual(self.rows()[name]["sha256"], self.before[name]["sha256"])
        self.assertEqual(self.rows()["spool.stremio"]["version"], "0.2.7")

    def test_interrupted_write_preserves_previous_catalogue(self):
        store.site(self.out)
        path = self.out / "official.json"
        original = path.read_bytes()
        write_text = pathlib.Path.write_text

        def interrupt(file, text):
            if file.name.startswith("official.json"):
                write_text(file, text[:4])
                raise OSError("disk full")
            return write_text(file, text)

        with patch.object(pathlib.Path, "write_text", interrupt), self.assertRaisesRegex(OSError, "disk full"):
            store.bump(self.out)
        self.assertEqual(path.read_bytes(), original)

    def test_superseded_releases_and_manual_entry_validation(self):
        name = "spool.emby"
        store.bump()
        self.release(name, "0.1.16", ["liveTv"])
        store.bump()
        entry = store.entries()[name]
        release, = entry["releases"]
        self.assertEqual(release["version"], "0.1.16")
        for change in ({"requires": []}, {"requires": ["searchItemTypes"]}, {"sha256": "0" * 64}):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                store.check_entry(dict(entry, releases=[dict(release, **change)]), name)
        with self.assertRaises(SystemExit):
            store.check_entry(dict(self.latest[name], appleAppStore=True), name)
        self.release(name, "0.1.17", [])
        store.bump()
        self.assertNotIn("releases", store.entries()[name])
        self.assertEqual(store.entries()[name]["version"], "0.1.17")


if __name__ == "__main__":
    unittest.main()
