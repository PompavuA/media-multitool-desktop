"""Accounts: cookies.txt parsing and building, the login-wall rules, DPAPI storage, and 'anonymous first' in the engine and the queue."""
import os
import sys
import tempfile
import time
import unittest
from http.cookies import SimpleCookie

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ["MEDIA_DESKTOP_HOME"] = tempfile.mkdtemp(prefix="md-test-")

import accounts as A  # noqa: E402
import engine  # noqa: E402
import jobs  # noqa: E402
import prefs as prefs_mod  # noqa: E402

IG = A.INSTAGRAM
NOW = int(time.time())
FUTURE = NOW + 10_000_000
JAR = ("# Netscape HTTP Cookie File\r\n\r\n"
       f".instagram.com\tTRUE\t/\tTRUE\t{FUTURE}\tcsrftoken\tabc\r\n"
       f"#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t{FUTURE}\tsessionid\tSECRET123\r\n"
       f".youtube.com\tTRUE\t/\tTRUE\t{FUTURE}\tSID\tother\r\n"
       "junk line\n")


class CookieFiles(unittest.TestCase):
    def test_parse_keeps_good_lines_and_httponly(self):
        cs = A.parse_netscape(JAR)
        self.assertEqual(["csrftoken", "sessionid", "SID"], [c.name for c in cs])
        self.assertTrue(cs[1].http_only and not cs[0].http_only)

    def test_only_the_services_own_cookies_are_kept(self):
        mine = A.cookies_for(IG, A.parse_netscape(JAR + "www.instagram.com.evil.example\tFALSE\t/\tTRUE\t0\tsessionid\tx\n"))
        self.assertEqual({"csrftoken", "sessionid"}, {c.name for c in mine})

    def test_build_round_trips(self):
        cs = A.cookies_for(IG, A.parse_netscape(JAR))
        text = A.build_netscape(cs)
        self.assertTrue(text.startswith(A.NETSCAPE_HEADER))
        self.assertEqual(cs, A.parse_netscape(text))
        self.assertIn("#HttpOnly_.instagram.com\tTRUE\t/\tTRUE", text)

    def test_checks(self):
        self.assertEqual("empty", A.check_cookies(IG, "  ")[0])
        self.assertEqual("not_cookies", A.check_cookies(IG, "hello world")[0])
        self.assertEqual("no_login", A.check_cookies(IG, ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tx")[0])
        self.assertEqual("no_login", A.check_cookies(IG, f".instagram.com\tTRUE\t/\tTRUE\t1\tsessionid\tx")[0])     # expired
        self.assertEqual("no_login", A.check_cookies(IG, '.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\t""')[0])      # emptied
        self.assertEqual("ok", A.check_cookies(IG, ".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tx")[0])             # 0 = session cookie
        status, found = A.check_cookies(IG, JAR)
        self.assertEqual(("ok", 2), (status, len(found)))

    def test_cookies_from_the_sign_in_window(self):
        a, b = SimpleCookie(), SimpleCookie()
        a["sessionid"] = "REAL"
        a["sessionid"].update({"domain": ".instagram.com", "path": "/", "secure": True, "httponly": True, "expires": "Mon, 01 Jan 0001 00:00:00 GMT"})
        a["other"] = "x"
        a["other"].update({"domain": ".example.com"})
        b["sessionid"] = ""
        b["sessionid"].update({"domain": "i.instagram.com"})
        b["ds_user_id"] = "7"
        b["ds_user_id"].update({"domain": ".instagram.com", "expires": time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(FUTURE))})
        got = {c.name: c for c in A.cookies_from_webview([b, a], IG, now=NOW)}     # the emptied one comes first and must not win
        self.assertEqual({"sessionid", "ds_user_id"}, set(got))
        self.assertEqual("REAL", got["sessionid"].value)
        self.assertTrue(got["sessionid"].http_only)
        self.assertEqual(NOW + A.YEAR, got["sessionid"].expires)      # a session cookie lasts a year
        self.assertEqual(FUTURE, got["ds_user_id"].expires)
        self.assertTrue(A.has_login(list(got.values())))
        self.assertFalse(A.has_login([]))


class Links(unittest.TestCase):
    def test_service_for(self):
        for u in ("https://www.instagram.com/reel/x/", "https://instagram.com/p/x", "https://i.instagram.com/a"):
            self.assertEqual(IG, A.service_for(u))
        for u in ("https://instagram.com.evil.example/p", "https://notinstagram.com/", "https://youtube.com/watch", "", None, "not a url"):
            self.assertIsNone(A.service_for(u))

    def test_app_links_never_navigate_the_sign_in_window(self):
        for u in ("instagram://login", "intent://x#Intent;end", "fb://profile", "market://details?id=x", "file:///C:/x", "javascript:alert(1)"):
            self.assertFalse(A.link_allowed(u), u)
        self.assertTrue(A.link_allowed("https://www.instagram.com/accounts/login/"))


class Rules(unittest.TestCase):
    def test_classify(self):
        c = A.classify_failure
        wall = "ERROR: [Instagram] x: Instagram sent an empty media response. Check if this post is accessible in your browser without being logged-in."
        self.assertEqual(A.NEEDS_LOGIN, c(wall, False))
        self.assertEqual(A.ACCOUNT_REFUSED, c(wall, True))
        self.assertEqual(A.SESSION_EXPIRED, c("WARNING: The provided cookies are no longer valid", True))
        self.assertEqual(A.NEEDS_LOGIN, c("The provided cookies are no longer valid", False))
        self.assertEqual(A.ACCOUNT_REFUSED, c("Video info extraction failed: HTTP Error 403", True))
        self.assertIsNone(c("Video info extraction failed: HTTP Error 403", False))
        self.assertIsNone(c("ERROR: Unable to resolve host", False))
        self.assertIsNone(c("ERROR: Unable to resolve host", True))
        self.assertIsNone(c(None, True))
        self.assertEqual(A.NEEDS_LOGIN, c("This video isn\u2019t available to everyone", False))     # curly apostrophe

    def test_retry_only_for_a_login_wall_with_an_account(self):
        wall = "Restricted video: you need to log in"
        self.assertTrue(A.retry_with_account(wall, True))
        self.assertFalse(A.retry_with_account(wall, False))
        self.assertFalse(A.retry_with_account("ERROR: HTTP Error 404", True))
        self.assertFalse(A.retry_with_account("Unable to resolve host", True))

    def test_messages_say_which_problem(self):
        self.assertIn("signed-in", A.login_message(A.NEEDS_LOGIN, IG))
        self.assertIn("can't see", A.login_message(A.ACCOUNT_REFUSED, IG))
        self.assertIn("expired", A.login_message(A.SESSION_EXPIRED, IG))


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
class Storage(unittest.TestCase):
    def setUp(self):
        self.prefs = prefs_mod.Prefs()
        self.prefs.set("accounts", [])
        self.acc = A.Accounts(self.prefs)
        self.cookies = A.cookies_for(IG, A.parse_netscape(JAR))

    def tearDown(self):
        self.acc.remove(IG)

    def test_dpapi_round_trip(self):
        blob = A.protect(b"hello cookies")
        self.assertNotIn(b"hello", blob)
        self.assertEqual(b"hello cookies", A.unprotect(blob))
        self.assertEqual(b"", A.unprotect(A.protect(b"")))
        with self.assertRaises(OSError):
            A.unprotect(b"not a blob")

    def test_saved_encrypted_never_plain_and_prefs_hold_no_cookie(self):
        self.acc.save(IG, self.cookies, imported=True)
        raw = (engine.data_dir() / "accounts" / "instagram.bin").read_bytes()
        self.assertNotIn(b"SECRET123", raw)
        self.assertNotIn("SECRET123", (engine.data_dir() / "prefs.json").read_text(encoding="utf-8"))
        self.assertEqual([("instagram", True, False)], [(a["service"], a["imported"], a["attention"]) for a in self.acc.list()])
        self.assertTrue(self.acc.has("https://www.instagram.com/reel/x/"))
        self.assertFalse(self.acc.has("https://youtube.com/watch?v=x"))

    def test_temp_copy_only_for_that_service_and_one_per_run(self):
        self.acc.save(IG, self.cookies, imported=False)
        self.assertIsNone(self.acc.temp_cookies("https://youtube.com/watch?v=x"))
        a, b = self.acc.temp_cookies("https://instagram.com/p/x"), self.acc.temp_cookies("https://instagram.com/p/x")
        try:
            self.assertNotEqual(a, b)
            self.assertIn("SECRET123", a.read_text())
            self.assertNotIn("SID", a.read_text())      # nothing from other sites
        finally:
            a.unlink(), b.unlink()

    def test_needs_a_login_and_remove_deletes_everything(self):
        with self.assertRaises(ValueError):
            self.acc.save(IG, [c for c in self.cookies if c.name != "sessionid"], imported=True)
        self.acc.save(IG, self.cookies, imported=False)
        self.acc.remove(IG)
        self.assertEqual([], self.acc.list())
        self.assertFalse((engine.data_dir() / "accounts" / "instagram.bin").exists())

    def test_expired_session_is_marked_and_a_lost_file_is_forgotten(self):
        self.acc.save(IG, self.cookies, imported=False)
        self.assertEqual(A.SESSION_EXPIRED, self.acc.note_failure("https://instagram.com/p/x", "cookies are no longer valid", True))
        self.assertTrue(self.acc.list()[0]["attention"])
        self.assertIn("expired", self.acc.explain("https://instagram.com/p/x", "login_required", True))
        self.assertIsNone(self.acc.explain("https://youtube.com/x", "login_required", True))
        (engine.data_dir() / "accounts" / "instagram.bin").unlink()
        self.assertEqual([], self.acc.list())

    def test_sweep_removes_leftover_copies(self):
        self.acc.save(IG, self.cookies, imported=False)
        p = self.acc.temp_cookies("https://instagram.com/p/x")
        self.acc.sweep_temp()
        self.assertFalse(p.exists())


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
class AnonymousFirst(unittest.TestCase):
    WALL = "ERROR: [Instagram] x: Instagram sent an empty media response."
    URL = "https://www.instagram.com/reel/abc/"

    def setUp(self):
        self.prefs = prefs_mod.Prefs()
        self.prefs.set("accounts", [])
        self.acc = A.Accounts(self.prefs)
        self.runs = []
        self._run, self._base, self._cache = engine._run, engine._base, engine.cache_dir
        engine._base = lambda extra_cache=True: ["yt-dlp"]

    def tearDown(self):
        engine._run, engine._base = self._run, self._base
        self.acc.remove(IG)

    def connect(self):
        self.acc.save(IG, A.cookies_for(IG, A.parse_netscape(JAR)), imported=True)

    def fake_run(self, wall_when_anonymous=True):
        def run(cmd, timeout=None):
            with_ck = "--cookies" in cmd
            if with_ck:
                path = cmd[cmd.index("--cookies") + 1]
                self.assertIn("SECRET123", open(path).read())
                self.last_ck = path
            self.runs.append(with_ck)
            if not with_ck and wall_when_anonymous:
                return 1, "", self.WALL
            return 0, '{"title": "T", "extractor_key": "Instagram"}', ""
        engine._run = run

    def test_info_without_account_says_so(self):
        self.fake_run()
        with self.assertRaises(engine.EngineError) as cm:
            engine.get_info(self.URL, self.acc)
        self.assertIn("signed-in", str(cm.exception))
        self.assertEqual([False], self.runs)                  # one anonymous attempt, no cache-clearing repeat

    def test_info_retries_once_with_account_and_keeps_no_info_file(self):
        self.connect()
        self.fake_run()
        m = engine.get_info(self.URL, self.acc)
        self.assertEqual([False, True], self.runs)
        self.assertTrue(m["needs_login"])
        self.assertIsNone(m["info_file"])                      # never an unencrypted copy of a session run
        self.assertFalse(os.path.exists(self.last_ck))          # the temp cookies are gone

    def test_info_ok_anonymously_never_touches_the_account(self):
        self.connect()
        self.fake_run(wall_when_anonymous=False)
        m = engine.get_info(self.URL, self.acc)
        self.assertEqual([False], self.runs)
        self.assertFalse(m["needs_login"])
        self.assertTrue(m["info_file"])

    def test_other_sites_never_get_the_account(self):
        self.connect()
        self.fake_run(wall_when_anonymous=False)
        engine.get_info("https://youtube.com/watch?v=x", self.acc)
        self.assertEqual([False], self.runs)

    def test_account_that_cannot_see_the_post(self):
        self.connect()
        engine._run = lambda cmd, timeout=None: (1, "", self.WALL)
        with self.assertRaises(engine.EngineError) as cm:
            engine.get_info(self.URL, self.acc)
        self.assertIn("can't see", str(cm.exception))


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
class QueueUsesTheRule(unittest.TestCase):
    def setUp(self):
        self.prefs = prefs_mod.Prefs()
        self.prefs.set("accounts", [])
        self.acc = A.Accounts(self.prefs)
        self.acc.save(IG, A.cookies_for(IG, A.parse_netscape(JAR)), imported=True)
        self.mgr = jobs.Manager(self.prefs, self.acc)
        self._orig = engine.run_download
        self.calls = []

    def tearDown(self):
        engine.run_download = self._orig
        self.acc.remove(IG)

    def job(self, needs_login=False):
        return jobs.Job({"url": "https://www.instagram.com/reel/abc/", "options": {"mode": "video"}, "needs_login": needs_login})

    def fake(self, wall=True):
        def run(url, o, out_dir, on_progress, on_proc, info_file=None, selection=None, cookies=None):
            self.calls.append(cookies is not None)
            if cookies is None and wall:
                return {"files": [], "errors": {}, "code": 1, "tail": "ERROR: [Instagram] x: Restricted video"}
            return {"files": [{"path": __file__, "index": 0}], "errors": {}, "code": 0, "tail": ""}
        engine.run_download = run

    def test_anonymous_first_then_the_account_once(self):
        self.fake()
        j = self.job()
        r = self.mgr._run_once(j, jobs.model.Options.from_dict(j.options), ".", lambda p: None, lambda p: None)
        self.assertEqual([False, True], self.calls)
        self.assertTrue(r["session"] and j.needs_login)

    def test_a_job_that_needed_login_goes_straight_to_the_account(self):
        self.fake()
        j = self.job(needs_login=True)
        self.mgr._run_once(j, jobs.model.Options.from_dict(j.options), ".", lambda p: None, lambda p: None)
        self.assertEqual([True], self.calls)

    def test_ordinary_failure_is_not_retried_with_the_account(self):
        engine.run_download = lambda *a, **k: self.calls.append(1) or {"files": [], "errors": {}, "code": 1, "tail": "ERROR: Unable to resolve host"}
        j = self.job()
        self.mgr._run_once(j, jobs.model.Options.from_dict(j.options), ".", lambda p: None, lambda p: None)
        self.assertEqual(1, len(self.calls))


if __name__ == "__main__":
    unittest.main()
