#!/usr/bin/env python3
"""Executable catalogue policy contract using real SDK archives, no live downloads."""
import importlib.util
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


class ReleaseNotes(unittest.TestCase):
    """Notes reach the catalogue only in the form Spool shows, and only for their own version."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = root = pathlib.Path(directory.name)
        (root / "providers").mkdir()
        (root / "official.txt").write_text("spool.test\n")
        self.payloads = {}
        for target in (patch.object(store, "ROOT", root),
                       patch.object(store, "fetch", side_effect=lambda url, limit: self.payloads[url])):
            self.fetch = target.start()
            self.addCleanup(target.stop)
        self.feed = "https://releases.example/feed.json"
        self.path = root / "providers/spool.test.json"

    def release(self, version, notes=None):
        source = self.root / "source"
        (source / "logic").mkdir(parents=True, exist_ok=True)
        (source / "logic/provider.mjs").write_text("export function createSource() { return { describe: () => ({}) }; }\n")
        manifest = {"format": 3, "capabilities": [], "id": "spool.test", "name": "Example Add-on",
                    "version": version, "entry": "logic/provider.mjs"}
        (source / "manifest.json").write_text(json.dumps(manifest))
        package = store.sdk.build(source, self.root / f"{version}.szo")
        entry = store.sdk.feed(package, f"https://releases.example/{version}.szo", notes)
        self.payloads[entry["url"]] = package.read_bytes()
        return entry

    def publish(self, entry):
        entry = dict(entry, appleAppStore=True, feed=self.feed)
        self.path.write_text(json.dumps(entry))
        return entry

    def site_rows(self):
        store.site(self.root / "site")
        return {name: json.loads((self.root / "site" / name).read_text())["providers"]
                for name in ("official.json", "index.json")}

    def test_valid_notes_pass_check_bump_and_site(self):
        self.publish(self.release("1.0.0", "Fixes sign-in for alex@example.com."))
        latest = self.release("1.1.0", "  Adds a search filter for Example Add-on.  ")
        self.payloads[self.feed] = json.dumps(latest).encode()
        for notes in ("A", "x" * store.sdk.MAX_NOTES, "  Padded, but one line.  ", "Café, naïve, 日本語."):
            with self.subTest(notes=notes):
                store.check_entry(dict(json.loads(self.path.read_text()), notes=notes), "spool.test")
        store.bump()
        self.assertEqual(json.loads(self.path.read_text())["notes"], "Adds a search filter for Example Add-on.")
        store.check([str(self.path)])
        for name, rows in self.site_rows().items():
            with self.subTest(file=name):
                self.assertEqual(rows[0]["version"], "1.1.0")
                self.assertEqual(rows[0]["notes"], "Adds a search filter for Example Add-on.")

    def test_check_refuses_notes_spool_would_drop(self):
        entry = self.publish(self.release("1.0.0"))
        for notes in (None, 42, ["Fixes sign-in."], "", "   ", "x" * (store.sdk.MAX_NOTES + 1),
                      "Fixes sign-in.\nAdds search.", "Fixes\rsign-in.", "Fixes\tsign-in.", "Fixes\x7fsign-in.",
                      "Fixes\x85sign-in.", "Details at https://example.com/notes", "See example.com://notes"):
            with self.subTest(notes=notes), self.assertRaisesRegex(SystemExit, r"^store: spool\.test: notes must be"):
                store.check_entry(dict(entry, notes=notes), "spool.test")
        self.fetch.assert_not_called()

    def test_bump_to_a_release_without_notes_drops_the_old_ones(self):
        self.publish(self.release("1.0.0", "Fixes sign-in."))
        self.payloads[self.feed] = json.dumps(self.release("1.1.0")).encode()
        store.bump()
        updated = json.loads(self.path.read_text())
        self.assertEqual(updated["version"], "1.1.0")
        self.assertNotIn("notes", updated)
        for rows in self.site_rows().values():
            self.assertNotIn("notes", rows[0])

    def test_entry_without_notes_is_listed_exactly_as_before(self):
        entry = self.publish(self.release("1.0.0"))
        before = {key: entry[key] for key in
                  ("id", "name", "version", "format", "url", "size", "sha256", "appleAppStore")}
        for name, rows in self.site_rows().items():
            with self.subTest(file=name):
                self.assertEqual(rows, [dict(before, official=True)])


if __name__ == "__main__":
    unittest.main()
