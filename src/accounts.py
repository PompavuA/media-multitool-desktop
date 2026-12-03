"""Signed-in accounts, ONE per service (Instagram for now). Port of the Android app's Accounts.kt.

The session cookies are as sensitive as a password, so:
  - they are kept as a Netscape cookies.txt encrypted with Windows DPAPI (current user), in the app's data folder;
  - yt-dlp gets a throwaway decrypted copy for ONE run, only for that service's links, deleted when the run ends;
  - they are never logged, never put in an error text and never shown.
prefs.json only says who is connected (service, when, needs attention), never a cookie.
"""
import ctypes
import os
import re
import sys
import tempfile
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import engine

NETSCAPE_HEADER = "# Netscape HTTP Cookie File"
YEAR = 365 * 24 * 3600


@dataclass(frozen=True)
class Service:
    id: str
    label: str
    domain: str


INSTAGRAM = Service("instagram", "Instagram", "instagram.com")
SERVICES = [INSTAGRAM]


def service_for(url):
    """The service whose account belongs to this link, by host: instagram.com and its subdomains only (not instagram.com.evil.example)."""
    try:
        host = (urlsplit((url or "").strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    return next((s for s in SERVICES if host == s.domain or host.endswith("." + s.domain)), None)


def service_by_id(sid):
    return next((s for s in SERVICES if s.id == sid), None)


# ---------------------------------------------------------------- cookies.txt

@dataclass(frozen=True)
class Cookie:
    domain: str
    name: str
    value: str
    path: str = "/"
    secure: bool = True
    expires: int = 0
    http_only: bool = False


def parse_netscape(text):
    """Every well-formed line of a Netscape cookies.txt (comments, blank lines and junk skipped; #HttpOnly_ lines kept; CRLF fine)."""
    out = []
    for raw in (text or "").splitlines():
        line, http_only = raw.rstrip("\r\n"), False
        if line.startswith("#HttpOnly_"):
            line, http_only = line[len("#HttpOnly_"):], True
        if not line.strip() or line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) < 7:
            continue
        domain, name = f[0].strip().lower(), f[5].strip()
        if not domain or not name:
            continue
        try:
            expires = int(f[4].strip())
        except ValueError:
            expires = 0
        out.append(Cookie(domain, name, f[6].strip(), f[2] or "/", f[3].strip().upper() == "TRUE", expires, http_only))
    return out


def cookies_for(service, cookies):
    """Only the cookies that belong to the service (.instagram.com, www.instagram.com); nothing from other sites is ever kept."""
    def mine(c):
        d = c.domain.lstrip(".")
        return d == service.domain or d.endswith("." + service.domain)
    return [c for c in cookies if mine(c)]


def has_login(cookies, now=None):
    """A real sessionid that hasn't expired (0 = a browser-session cookie without a date)."""
    now = time.time() if now is None else now
    return any(c.name == "sessionid" and c.value.strip() not in ("", '""') and (c.expires == 0 or c.expires > now) for c in cookies)


def check_cookies(service, text, now=None):
    """What the import box says about a pasted or picked text: ('empty'|'not_cookies'|'no_login'|'ok', cookies)."""
    if not (text or "").strip():
        return "empty", []
    allc = parse_netscape(text)
    if not allc:
        return "not_cookies", []
    mine = cookies_for(service, allc)
    return ("ok", mine) if has_login(mine, now) else ("no_login", [])


def build_netscape(cookies):
    """A cookies.txt yt-dlp reads: header + the standard 7 tab-separated fields per cookie."""
    lines = [NETSCAPE_HEADER]
    for c in cookies:
        lines.append("\t".join([("#HttpOnly_" if c.http_only else "") + c.domain, "TRUE" if c.domain.startswith(".") else "FALSE", c.path,
                                "TRUE" if c.secure else "FALSE", str(int(c.expires)), c.name, c.value]))
    return "\n".join(lines) + "\n"


def cookies_from_webview(items, service, now=None):
    """What pywebview's window.get_cookies() returns (http.cookies.SimpleCookie objects) -> Cookie list, for this service only.
    A name set on more than one host: the first one with a value wins, so an emptied cookie never hides a real one."""
    now = int(time.time() if now is None else now)
    found = []
    for item in items or []:
        for name, m in item.items():
            domain = (m["domain"] or "").lower()
            if not domain:
                domain = "." + service.domain
            expires = 0
            year = re.search(r"(?<!\d)(\d{4})(?!\d)", m["expires"] or "")
            if m["expires"] and not (year and int(year.group(1)) < 1980):     # WebView2 writes a session cookie's date as year 0001
                try:
                    expires = int(parsedate_to_datetime(m["expires"]).timestamp())
                except (TypeError, ValueError):
                    expires = 0
            if expires < 86400 * 365:        # a session cookie: keep it for a year, like the Android app
                expires = now + YEAR
            found.append(Cookie(domain, name, m.value, m["path"] or "/", bool(m["secure"]), expires, bool(m["httponly"])))
    mine = cookies_for(service, found)
    best = {}
    for c in mine:
        if c.name not in best or (not best[c.name].value.strip('"') and c.value.strip('"')):
            best[c.name] = c
    return list(best.values())


# ---------------------------------------------------------------- the sign-in window

def link_allowed(url):
    """The sign-in window stays on web pages. Links that try to open an app (instagram://, intent://, fb://, market://, anything not http/https) are dropped."""
    return (url or "").strip().lower().startswith(("http://", "https://"))


def is_challenge(url):
    path = (urlsplit((url or "").strip()).path or "").lower()
    return any(p in path for p in ("/challenge", "/accounts/suspended", "/accounts/login/two_factor", "/auth_platform"))


# ---------------------------------------------------------------- failures that need a login

NEEDS_LOGIN, ACCOUNT_REFUSED, SESSION_EXPIRED = "needs_login", "account_refused", "session_expired"

_EXPIRED = ("cookies are no longer valid", "login_required", "checkpoint_required", "http error 401")
_LOGIN_WALL = ("empty media response", "restricted video", "isn't available to everyone", "certain audiences", "only available for registered users",
               "redirected to the login page", "locked behind the login page", "you need to log in", "content is unreachable", "--cookies for the authentication")
# with a session yt-dlp asks Instagram's logged-in API first; a post the account may not see fails there with 400/403/404
_REFUSED_SIGNED_IN = ("video info extraction failed: http error 400", "video info extraction failed: http error 403", "video info extraction failed: http error 404")


def classify_failure(message, connected):
    """Reads yt-dlp's whole error output (warnings included). None = an ordinary failure (network, unsupported, ...): nothing to do with accounts."""
    m = (message or "").lower().replace("’", "'")
    expired = any(p in m for p in _EXPIRED)
    wall = any(p in m for p in _LOGIN_WALL)
    if connected and expired:
        return SESSION_EXPIRED
    if connected and (wall or any(p in m for p in _REFUSED_SIGNED_IN)):
        return ACCOUNT_REFUSED
    if not connected and (wall or "cookies are no longer valid" in m):
        return NEEDS_LOGIN
    return None


def retry_with_account(message, has_account):
    """Anonymous first: a failed anonymous run is repeated with the saved account only when it failed for want of a login and an account exists."""
    return bool(has_account) and classify_failure(message, connected=False) == NEEDS_LOGIN


def login_message(failure, service):
    return {NEEDS_LOGIN: f"{service.label} only shows this post to signed-in accounts. Add your account in Settings, Accounts.",
            ACCOUNT_REFUSED: f"Your {service.label} account can't see this post. It may be age-restricted or hidden for it.",
            SESSION_EXPIRED: f"Your {service.label} session has expired. Open Settings, Accounts to sign in again."}[failure]


# ---------------------------------------------------------------- Windows DPAPI (current user)

_ENTROPY = b"MediaMultiToolDesktop.accounts.v1"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _crypt(fn_name, data):
    if sys.platform != "win32":
        raise OSError("Windows DPAPI is only available on Windows")
    fn = getattr(ctypes.windll.crypt32, fn_name)
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    fn.restype = wintypes.BOOL
    src, keep1 = _blob(data)
    ent, keep2 = _blob(_ENTROPY)
    out = _Blob()
    if not fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0, ctypes.byref(out)):
        raise OSError(f"{fn_name} failed ({ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(data):
    return _crypt("CryptProtectData", data)


def unprotect(data):
    return _crypt("CryptUnprotectData", data)


# ---------------------------------------------------------------- storage

class Accounts:
    def __init__(self, prefs):
        self.prefs = prefs

    def _dir(self):
        d = engine.data_dir() / "accounts"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _file(self, s):
        return self._dir() / f"{s.id}.bin"

    @staticmethod
    def temp_dir():
        return Path(tempfile.gettempdir()) / "mmd-cookies"

    def list(self):
        """Connected accounts as the page shows them. Forgets those whose encrypted file is gone."""
        out = []
        for a in self.prefs.get("accounts") or []:
            s = service_by_id(a.get("service"))
            if s and self._file(s).exists():
                out.append({"service": s.id, "label": s.label, "domain": s.domain, "since": a.get("since", 0),
                            "imported": bool(a.get("imported")), "attention": bool(a.get("attention"))})
        return out

    def has(self, url):
        s = service_for(url)
        return bool(s and self._file(s).exists())

    def _write_meta(self, entries):
        self.prefs.set("accounts", entries)

    def save(self, s, cookies, imported):
        mine = cookies_for(s, cookies)
        if not has_login(mine):
            raise ValueError("no login in these cookies")
        f = self._file(s)
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(protect(build_netscape(mine).encode("utf-8")))
        os.replace(tmp, f)
        keep = [a for a in self.prefs.get("accounts") or [] if a.get("service") != s.id]
        self._write_meta(keep + [{"service": s.id, "since": int(time.time() * 1000), "imported": bool(imported), "attention": False}])

    def remove(self, s):
        self._file(s).unlink(missing_ok=True)
        self._write_meta([a for a in self.prefs.get("accounts") or [] if a.get("service") != s.id])

    def mark_expired(self, s):
        meta = self.prefs.get("accounts") or []
        if any(a.get("service") == s.id and not a.get("attention") for a in meta):
            self._write_meta([dict(a, attention=True) if a.get("service") == s.id else a for a in meta])

    def note_failure(self, url, message, session_used):
        """Classifies a failed yt-dlp run on this link (`session_used`: the account was used for that run). An expired session marks the account as needing attention."""
        s = service_for(url)
        if not s:
            return None
        f = classify_failure(message, session_used)
        if f == SESSION_EXPIRED:
            self.mark_expired(s)
        return f

    def explain(self, url, raw, session_used):
        """The plain-words reason (no account / account can't see it / session expired) for a failed run, or None for an ordinary failure."""
        f = self.note_failure(url, raw, session_used)
        return login_message(f, service_for(url)) if f else None

    def temp_cookies(self, url):
        """A throwaway decrypted cookies.txt for ONE yt-dlp run on this link, or None when its service has no account (or isn't a service).
        The caller deletes it afterwards: yt-dlp writes back to it, so it is never reused."""
        s = service_for(url)
        f = s and self._file(s)
        if not f or not f.exists():
            return None
        try:
            text = unprotect(f.read_bytes())
        except OSError:
            self.mark_expired(s)       # different Windows user or damaged: sign in again
            return None
        d = self.temp_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{uuid.uuid4().hex}.txt"
        p.write_bytes(text)
        return p

    def sweep_temp(self):
        """Leftover temp copies from a run that was killed."""
        import shutil
        shutil.rmtree(self.temp_dir(), ignore_errors=True)
