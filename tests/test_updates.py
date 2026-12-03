"""The 'new version on GitHub' check: version comparison, what GitHub's answer means, the 12-hour rule, and what the page may ask for."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ["MEDIA_DESKTOP_HOME"] = tempfile.mkdtemp(prefix="md-test-")

import app  # noqa: E402
import engine  # noqa: E402

PAGE = f"https://github.com/{engine.REPO}/releases/tag/v9.0"


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def answer(payload=None, error=None):
    def fake(req, timeout=None):
        if error:
            raise error
        return FakeResponse(json.dumps(payload).encode())
    return fake


class Versions(unittest.TestCase):
    def test_numbers_not_text(self):
        n = engine.is_newer
        self.assertTrue(n("2.10", "2.9"))
        self.assertTrue(n("v1.2.3", "1.2.2"))
        self.assertFalse(n("v2.1", "2.1"))
        self.assertFalse(n("2.0", "2.1"))
        self.assertTrue(n("2.1.1", "2.1"))
        self.assertFalse(n("2.1", "2.1.0"))

    def test_final_beats_its_own_test_build_but_test_builds_never_count(self):
        n = engine.is_newer
        self.assertTrue(n("2.2", "2.2-test1"))
        self.assertTrue(n("2.3", "2.2-test1"))
        self.assertFalse(n("2.2-test2", "2.2-test1"))      # a test build is never an update
        self.assertFalse(n("2.2-test1", "2.2"))
        self.assertTrue(n("2.3-test1", "2.2"))              # numerically higher; only same-version test builds are special-cased

    def test_unparsable_is_not_newer(self):
        for bad in ("", None, "abc", "1.x", "1..2", "latest"):
            self.assertFalse(engine.is_newer(bad, "1.0"), bad)
            self.assertFalse(engine.is_newer("2.0", bad), bad)

    def test_parts(self):
        self.assertEqual((1, 0, 1), engine.version_parts("v1.0.1-beta.2"))
        self.assertIsNone(engine.version_parts("1.0.1a"))


class ParseRelease(unittest.TestCase):
    def test_tag_and_page(self):
        self.assertEqual({"version": "9.0", "url": PAGE}, engine.parse_release({"tag_name": "v9.0", "html_url": PAGE}))

    def test_page_must_be_on_github(self):
        for url in ("https://evil.example/x", "http://github.com/x", None, 5):
            self.assertEqual(engine.RELEASES_PAGE, engine.parse_release({"tag_name": "1.2", "html_url": url})["url"])

    def test_only_top_level_keys_count(self):
        j = {"author": {"html_url": "https://github.com/someone", "tag_name": "v99"}, "tag_name": "v3.0"}
        self.assertEqual({"version": "3.0", "url": engine.RELEASES_PAGE}, engine.parse_release(j))

    def test_garbage(self):
        for j in (None, [], {}, {"tag_name": "nightly"}, {"tag_name": ""}):
            self.assertIsNone(engine.parse_release(j))


class Fetch(unittest.TestCase):
    def setUp(self):
        self._open = urllib.request.urlopen

    def tearDown(self):
        urllib.request.urlopen = self._open

    def test_good_answer_and_silent_failures(self):
        urllib.request.urlopen = answer({"tag_name": "v9.0", "html_url": PAGE})
        self.assertEqual("9.0", engine.fetch_latest()["version"])
        for err in (urllib.error.HTTPError("u", 404, "Not Found", {}, None), urllib.error.URLError("offline"), TimeoutError()):
            urllib.request.urlopen = answer(error=err)
            self.assertIsNone(engine.fetch_latest())
        urllib.request.urlopen = lambda req, timeout=None: FakeResponse(b"<html>")
        self.assertIsNone(engine.fetch_latest())


class WhatThePageMayAsk(unittest.TestCase):
    def setUp(self):
        self.api = app.Api()
        self.api.set_pref("check_updates", True)
        self.api._prefs.set("update_checked", 0)
        self.api._prefs.set("update_latest", None)
        self._fetch, self._open = engine.fetch_latest, app.webbrowser.open
        self.calls = 0

        def fake():
            self.calls += 1
            return {"version": "99.0", "url": PAGE}
        engine.fetch_latest = fake

    def tearDown(self):
        engine.fetch_latest, app.webbrowser.open = self._fetch, self._open

    def test_newer_release_sets_the_dot_and_is_remembered(self):
        u = self.api.check_app_update()
        self.assertTrue(u["newer"])
        self.assertEqual(("99.0", PAGE), (u["version"], u["url"]))
        self.assertTrue(self.api.update_info()["newer"])     # still known without asking again

    def test_at_most_once_every_12_hours(self):
        self.api.check_app_update()
        self.api.check_app_update()
        self.assertEqual(1, self.calls)
        self.api._prefs.set("update_checked", time.time() - engine.CHECK_EVERY - 5)
        self.api.check_app_update()
        self.assertEqual(2, self.calls)

    def test_failure_does_not_save_the_check_time(self):
        engine.fetch_latest = lambda: None
        self.api.check_app_update()
        self.assertEqual(0, self.api._prefs.get("update_checked"))

    def test_dot_clears_only_when_installed_catches_up(self):
        self.api._prefs.set("update_latest", {"version": app.APP_VERSION, "url": PAGE})
        self.assertFalse(self.api.update_info()["newer"])

    def test_setting_off_means_no_check_no_dot_but_the_button_still_works(self):
        self.api.check_app_update()
        self.api.set_pref("check_updates", False)
        engine.fetch_latest = lambda: self.fail("must not ask GitHub when the setting is off")
        self.api._prefs.set("update_checked", 0)
        u = self.api.check_app_update()
        self.assertFalse(u["newer"])
        self.assertEqual(engine.RELEASES_PAGE, u["url"])

    def test_only_this_repository_can_be_opened(self):
        opened = []
        app.webbrowser.open = opened.append
        good = f"https://github.com/{engine.REPO}/releases/latest"
        for u in (good, "https://example.com/", "https://github.com/someone-else/repo", f"https://github.com/{engine.REPO}evil/x", "file:///C:/Windows/System32/calc.exe"):
            self.api.open_url(u)
        self.assertEqual([good], opened)


if __name__ == "__main__":
    unittest.main()
