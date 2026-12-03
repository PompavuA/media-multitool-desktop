"""Media MultiTool Desktop: window, the API the page calls, and a dev-only HTTP bridge for testing the UI in a browser.

    python app.py              the app
    python app.py --dev 5190   serve the UI and API on 127.0.0.1:5190 (no window), for browser testing
"""
import json
import os
import re
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import accounts
import engine
import jobs
import prefs as prefs_mod
import winutil

APP_VERSION = "1.2"
UI = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "ui"


class Api:
    """Everything the page can call. Public methods are exposed to JavaScript, so internals start with an underscore."""

    def __init__(self):
        self._window = None
        self._prefs = prefs_mod.Prefs()
        self._accounts = accounts.Accounts(self._prefs)
        self._jobs = jobs.Manager(self._prefs, self._accounts)
        self._signin = {"state": "idle", "service": None, "message": ""}
        self._setup = {"running": False, "text": "", "fraction": 0.0, "error": None}

    # ---- start up
    def boot(self):
        st = engine.tool_status()
        self._accounts.sweep_temp()
        threading.Thread(target=self._daily_update, daemon=True).start()
        return {"prefs": self._prefs.all(), "tools": {"ready": st["ready"], "missing": st["missing"]}, "app_version": APP_VERSION, "update": self.update_info()}

    def _daily_update(self):
        if not engine.tool_status()["paths"]["yt-dlp"] or time.time() - self._prefs.get("last_update") < 86400:
            return
        try:
            engine.update_ytdlp(self._prefs.get("nightly"))
        finally:
            self._prefs.set("last_update", time.time())

    def setup_tools(self):
        """Downloads yt-dlp, ffmpeg and Deno into the app's folder. Only called after the user presses the button."""
        if self._setup["running"]:
            return
        self._setup.update(running=True, error=None, text="Starting…", fraction=0.0)

        def work():
            try:
                engine.setup_tools(engine.tool_status()["missing"], lambda t, f: self._setup.update(text=t, fraction=f))
            except Exception as e:
                self._setup["error"] = f"Couldn't download the tools: {e}"
            self._setup["running"] = False
        threading.Thread(target=work, daemon=True).start()

    def setup_status(self):
        return dict(self._setup, ready=engine.tool_status()["ready"])

    # ---- links
    def clipboard_links(self):
        return self.links(winutil.clipboard_text())

    def links(self, text):
        """All the links in a pasted block, one per line or separated by spaces."""
        out = []
        for tok in re.split(r"[\s,]+", text or ""):
            u = engine.find_url(tok)
            if u and u not in out:
                out.append(u)
        return out

    def preview(self, url):
        try:
            return engine.preview(url)
        except Exception:
            return None

    def info(self, url):
        try:
            return {"media": engine.get_info(url, self._accounts)}
        except engine.EngineError as e:
            return {"error": str(e)}
        except Exception as e:
            return {"error": f"Couldn't read this link. ({e})"}

    # ---- queue
    def add_jobs(self, specs):
        return self._jobs.add(specs)

    def state(self):
        return self._jobs.state()

    def remove_job(self, job_id):
        self._jobs.remove(job_id)

    def retry_job(self, job_id):
        self._jobs.retry(job_id)

    def retry_failed(self, history_id):
        return self._jobs.retry_failed(history_id)

    def clear_history(self):
        self._jobs.clear_history()

    def delete_files(self, history_id):
        return self._jobs.delete_files(history_id)

    def open_file(self, history_id):
        e = self._jobs.history_entry(history_id)
        if e and e["files"]:
            winutil.open_path(e["files"][0]["path"])

    def reveal(self, history_id):
        e = self._jobs.history_entry(history_id)
        if e and e["files"]:
            winutil.reveal(e["files"][0]["path"])

    def reveal_folder(self, mode):
        winutil.reveal(self._prefs.get({"video": "dir_video", "audio": "dir_audio", "gif": "dir_gif"}[mode]))

    # ---- settings
    def set_pref(self, key, value):
        self._prefs.set(key, value)
        if key == "simul":
            self._jobs.pump()
        if key == "nightly":
            self._prefs.set("last_update", 0)

    def choose_folder(self, current):
        """The normal Windows folder picker. Returns the chosen path, or None."""
        if not self._window:
            return None
        import webview
        start = current if current and os.path.isdir(current) else str(Path.home())
        res = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=start)
        return os.path.normpath(res[0]) if res else None

    # ---- new versions of this app
    def update_info(self):
        """What the page shows: the installed version and, if GitHub is known to have a newer one, its version and page.
        With the setting off nothing is reported as new (the Info button still opens the releases page)."""
        latest = self._prefs.get("update_latest")
        newer = bool(self._prefs.get("check_updates") and isinstance(latest, dict) and engine.is_newer(latest.get("version"), APP_VERSION))
        return {"current": APP_VERSION, "newer": newer, "version": latest["version"] if newer else None,
                "url": latest["url"] if newer else engine.RELEASES_PAGE}

    def check_app_update(self):
        """Asks GitHub for the latest release, at most once every 12 hours and never with the setting off. Failures are silent:
        the check time is saved only after a good answer, so the next start tries again."""
        if self._prefs.get("check_updates") and time.time() - self._prefs.get("update_checked") >= engine.CHECK_EVERY:
            r = engine.fetch_latest()
            if r:
                self._prefs.set("update_latest", r)
                self._prefs.set("update_checked", time.time())
        return self.update_info()

    def open_url(self, url):
        """Opens a page of this app's own GitHub repository in the browser. Nothing else can be opened from the page."""
        url = str(url)
        if url == f"https://github.com/{engine.REPO}" or url.startswith(f"https://github.com/{engine.REPO}/"):
            webbrowser.open(url)

    # ---- accounts
    def accounts_state(self):
        return {"accounts": self._accounts.list(), "warned": bool(self._prefs.get("accounts_warned")), "signin": dict(self._signin)}

    def accounts_ack_warning(self):
        self._prefs.set("accounts_warned", True)

    def accounts_remove(self, service_id):
        s = accounts.service_by_id(service_id)
        if s:
            self._accounts.remove(s)

    def accounts_check(self, service_id, text):
        """What a pasted cookies.txt holds: {status: empty|not_cookies|no_login|ok, count}."""
        s = accounts.service_by_id(service_id)
        status, found = accounts.check_cookies(s, text) if s else ("empty", [])
        return {"status": status, "count": len(found)}

    def accounts_import(self, service_id, text):
        s = accounts.service_by_id(service_id)
        status, found = accounts.check_cookies(s, text) if s else ("empty", [])
        if status != "ok":
            return {"status": status}
        try:
            self._accounts.save(s, found, imported=True)
        except OSError:
            return {"status": "error"}
        return {"status": "ok"}

    def accounts_pick_file(self):
        """The Windows file picker for a cookies.txt. Returns its text (None if cancelled, '' if it can't be read)."""
        if not self._window:
            return None
        import webview
        res = self._window.create_file_dialog(webview.FileDialog.OPEN, directory=str(Path.home() / "Downloads"),
                                              file_types=("Cookie files (*.txt)", "All files (*.*)"))
        if not res:
            return None
        try:
            p = Path(res[0])
            return p.read_text(encoding="utf-8", errors="replace") if p.stat().st_size < 2_000_000 else ""
        except OSError:
            return ""

    def accounts_sign_in(self, service_id):
        s = accounts.service_by_id(service_id)
        if not s or self._signin["state"] == "open":
            return
        if not self._window:
            self._signin = {"state": "failed", "service": s.id, "message": "Signing in needs the app window (it isn't available in the browser test mode)."}
            return
        self._signin = {"state": "open", "service": s.id, "message": ""}
        threading.Thread(target=self._sign_in, args=(s,), daemon=True).start()

    def accounts_sign_in_status(self):
        return dict(self._signin)

    def _sign_in(self, s):
        """A separate window on the service's own login page. When its session cookie shows up the window closes, the session is
        stored and the window's own cookies and storage are wiped. Closing the window first ends it with a plain message."""
        import webview
        w = None
        got = None
        try:
            w = webview.create_window(f"Sign in to {s.label}", url=f"https://www.{s.domain}/accounts/login/", width=520, height=800, min_size=(420, 560),
                                      background_color="#ffffff")
            closed = threading.Event()
            w.events.closed += closed.set
            w.events.loaded += lambda: _guard_links(w)
            while not closed.is_set():
                time.sleep(1)
                try:
                    found = accounts.cookies_from_webview(w.get_cookies(), s)
                except Exception:
                    continue                       # not loaded yet, or just closed
                if accounts.has_login(found):
                    got = found
                    break
            if got:
                self._accounts.save(s, got, imported=False)
        except Exception as e:
            self._signin = {"state": "failed", "service": s.id, "message": f"Couldn't open the sign-in window. ({type(e).__name__})"}
            return
        finally:
            if w:
                try:
                    w.clear_cookies()
                    w.evaluate_js("try{localStorage.clear();sessionStorage.clear()}catch(e){}")
                except Exception:
                    pass
                try:
                    w.destroy()
                except Exception:
                    pass
        self._signin = ({"state": "done", "service": s.id, "message": ""} if got else
                        {"state": "closed", "service": s.id, "message": f"The window was closed before {s.label} accepted a login. If you typed a password, "
                         f"check it: after a wrong password {s.label} shows a captcha and then a logged-out page. You can also use Import cookies instead."})

    def versions(self):
        return {"yt_dlp": engine.ytdlp_version(), "ffmpeg": engine.ffmpeg_version(), "app": APP_VERSION}

    def update_ytdlp(self):
        r = engine.update_ytdlp(self._prefs.get("nightly"))
        self._prefs.set("last_update", __import__("time").time())
        return dict(r, version=engine.ytdlp_version())

    def sites(self):
        try:
            return engine.sites()
        except Exception:
            return []

    def clear_cache(self):
        engine.clear_cache()


def _guard_links(window):
    """App links (instagram://, intent://, fb://, market://) must not navigate the sign-in window: anything that isn't http(s) is cancelled.
    Reaches WebView2 through the window's native form, so it is best effort: without it the page still works."""
    if getattr(window, "_mmd_guarded", False):
        return
    try:
        from System import Func, Type

        def attach():                       # WebView2 may only be touched on the window's own UI thread
            try:
                core = window.native.browser.webview.CoreWebView2

                def block(sender, args):
                    if not accounts.link_allowed(args.Uri):
                        args.Cancel = True
                core.NavigationStarting += block
                window._mmd_guarded = True
            except Exception:
                pass
        window.native.Invoke(Func[Type](attach))
    except Exception:
        pass


# ---------------------------------------------------------------- dev bridge

def serve_dev(api, port):
    """Serves ui/ and exposes the Api as POST /api/<method> with a JSON list of arguments. 127.0.0.1 only."""
    names = {n for n in dir(api) if not n.startswith("_") and callable(getattr(api, n))}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _local(self):
            return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

        def do_GET(self):
            path = self.path.split("?")[0].lstrip("/") or "index.html"
            f = (UI / path).resolve()
            if not self._local() or UI.resolve() not in f.parents or not f.is_file():
                self.send_error(404)
                return
            mime = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
                    ".png": "image/png", ".ico": "image/x-icon"}.get(f.suffix, "application/octet-stream")
            data = f.read_bytes()
            if f.name == "index.html":
                data = data.replace(b"<head>", b"<head><script>window.DEV_BRIDGE = true</script>", 1)  # tells the page to use fetch, not pywebview
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            name = self.path.removeprefix("/api/")
            if not self._local() or name not in names:
                self.send_error(404)
                return
            args = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "[]")
            try:
                body = json.dumps({"ok": getattr(api, name)(*args)}).encode()
            except Exception as e:
                body = json.dumps({"error": f"{type(e).__name__}: {e}"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    print(f"Dev server on http://127.0.0.1:{port}/")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


def main():
    api = Api()
    if "--dev" in sys.argv:
        engine.ALLOW_PATH_YTDLP = True
        serve_dev(api, int(sys.argv[sys.argv.index("--dev") + 1]))
        return
    import webview
    if sys.platform == "win32":   # taskbar: group and icon under this app, not under python.exe
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(winutil.AUMID)
    api._window = webview.create_window(winutil.APP_NAME, url=str(UI / "index.html"), js_api=api, width=1080, height=720,
                                        min_size=(900, 600), background_color="#000000")
    webview.start(icon=str(UI / "img" / "app.ico"), storage_path=str(engine.data_dir() / "webview"))


if __name__ == "__main__":
    main()
