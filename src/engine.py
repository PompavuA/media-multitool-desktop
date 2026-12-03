"""Talks to the outside tools: yt-dlp.exe, ffmpeg and Deno. Finds them, downloads them on first run,
reads what a link offers, and runs one download as a child process while parsing its progress."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import model

WIN = sys.platform == "win32"
NO_WINDOW = 0x08000000 if WIN else 0  # CREATE_NO_WINDOW: no console flash for every yt-dlp run
INFO_MAX_AGE = 4 * 3600               # YouTube's download links expire after ~6 h

TOOL_URLS = {
    "yt-dlp": "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe",
    "ffmpeg": "https://github.com/yt-dlp/FFmpeg-Builds/releases/latest/download/ffmpeg-master-latest-win64-gpl.zip",
    "deno": "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip",
}


class EngineError(Exception):
    pass


def _store_python():
    """The Microsoft Store build of Python silently redirects writes under %LOCALAPPDATA% into a private package folder,
    where a program started from there (yt-dlp.exe) can't find its own files."""
    return "WindowsApps" in (sys.base_prefix or "")


def data_dir():
    """Where the app keeps tools, settings, history and caches (MEDIA_DESKTOP_HOME overrides it for tests)."""
    env = os.environ.get("MEDIA_DESKTOP_HOME")
    if env:
        base = Path(env)
    elif _store_python():
        base = Path.home() / ".media-desktop"     # outside the redirected folders, so downloaded tools can run
    else:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "MediaDesktop"
    base.mkdir(parents=True, exist_ok=True)
    return base


def bin_dir():
    return data_dir() / "bin"


def cache_dir():
    return data_dir() / "cache"


# ---------------------------------------------------------------- new versions of this app

REPO = "PompavuA/media-multitool-desktop"     # the one place that names the repository
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
CHECK_EVERY = 12 * 3600                       # seconds between two update checks


def version_parts(v):
    """'v2.2-test1' -> (2, 2). None when it isn't dot-separated numbers (unparsable is never newer)."""
    core = str(v or "").strip().lstrip("vV").split("-")[0].split("+")[0]
    parts = core.split(".")
    if not core or any(not p.isdigit() or len(p) > 6 for p in parts):
        return None
    return tuple(int(p) for p in parts)


def is_newer(remote, installed):
    """'2.10' > '2.9'; 'v2.1' == '2.1'; a final release beats its own test build ('2.2' > '2.2-test1'); test builds of one version never beat it;
    anything unreadable is not newer."""
    r, i = version_parts(remote), version_parts(installed)
    if r is None or i is None:
        return False
    n = max(len(r), len(i))
    r, i = r + (0,) * (n - len(r)), i + (0,) * (n - len(i))
    if r != i:
        return r > i
    return "-" in str(installed).strip() and "-" not in str(remote).strip()


def parse_release(j):
    """GitHub's 'latest release' answer -> {'version', 'url'}, or None if it isn't a clean answer.
    Only the top-level tag_name and html_url count (the nested 'author' object has an html_url too); the page must be on github.com."""
    if not isinstance(j, dict):
        return None
    tag = str(j.get("tag_name") or "").strip().lstrip("vV")
    if version_parts(tag) is None:
        return None
    url = j.get("html_url")
    return {"version": tag, "url": url if isinstance(url, str) and url.startswith("https://github.com/") else RELEASES_PAGE}


def fetch_latest(timeout=5):
    """One plain request, no account. None for anything that isn't a clean answer (offline, no release yet, rate limit...)."""
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                 headers={"User-Agent": "MediaMultiToolDesktop", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return parse_release(json.load(r))
    except (OSError, ValueError, AttributeError):
        return None


# ---------------------------------------------------------------- tools

# yt-dlp must be the app's own self-updating copy: one from pip or a package manager can't update itself.
# `app.py --dev` (or this variable) allows the copy on PATH, for development.
ALLOW_PATH_YTDLP = bool(os.environ.get("MEDIA_DESKTOP_USE_PATH_YTDLP"))


def find_tool(name):
    """The app's own copy first, then a copy bundled next to a frozen exe, then (ffmpeg and Deno only) whatever is on PATH."""
    exe = name + (".exe" if WIN else "")
    candidates = [bin_dir() / exe]
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(Path(bundle) / "bin" / exe)
    for c in candidates:
        if c.is_file():
            return str(c)
    if name == "yt-dlp" and not ALLOW_PATH_YTDLP:
        return None
    return shutil.which(name)


def tool_status():
    paths = {n: find_tool(n) for n in ("yt-dlp", "ffmpeg", "deno")}
    missing = [n for n, p in paths.items() if not p]
    return {"paths": paths, "ready": not missing, "missing": missing}   # Deno too: without it YouTube links fail


def _extract(zip_path, wanted, dest):
    """Copies the files named in `wanted` (matched by file name, any folder inside the zip) into dest."""
    dest.mkdir(parents=True, exist_ok=True)
    found = set()
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            base = os.path.basename(info.filename)
            if base in wanted:
                with z.open(info) as src, open(dest / base, "wb") as out:
                    shutil.copyfileobj(src, out)
                found.add(base)
    missing = set(wanted) - found
    if missing:
        raise EngineError("Missing in download: " + ", ".join(sorted(missing)))


def download_file(url, dest, on_bytes=None):
    req = urllib.request.Request(url, headers={"User-Agent": "MediaDesktop"})
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as out:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 16):
            out.write(chunk)
            done += len(chunk)
            if on_bytes:
                on_bytes(done, total)


def setup_tools(missing, on_progress):
    """Downloads the missing tools into the app's bin folder. on_progress(step_text, fraction)."""
    bin_dir().mkdir(parents=True, exist_ok=True)
    steps = [n for n in ("yt-dlp", "ffmpeg", "deno") if n in missing]
    for i, name in enumerate(steps):
        def tick(done, total, i=i, name=name):
            on_progress(f"Downloading {name}…", (i + (done / total if total else 0)) / len(steps))
        url = TOOL_URLS[name]
        if name == "yt-dlp":
            tmp = bin_dir() / "yt-dlp.exe.part"
            download_file(url, tmp, tick)
            os.replace(tmp, bin_dir() / "yt-dlp.exe")
        else:
            with tempfile.TemporaryDirectory() as td:
                z = Path(td) / (name + ".zip")
                download_file(url, z, tick)
                _extract(z, {"ffmpeg.exe", "ffprobe.exe"} if name == "ffmpeg" else {"deno.exe"}, bin_dir())
    on_progress("Done", 1.0)


def _base(extra_cache=True):
    st = tool_status()["paths"]
    if not st["yt-dlp"]:
        raise EngineError("yt-dlp is not installed yet")
    cmd = [st["yt-dlp"], "--ignore-config", "--encoding", "utf-8", "--no-colors"]   # --ignore-config: a config file of the user's own must not change what the app asks for
    if st["ffmpeg"]:
        cmd += ["--ffmpeg-location", str(Path(st["ffmpeg"]).parent)]
    if st["deno"]:
        cmd += ["--js-runtimes", f"deno:{st['deno']}"]  # YouTube needs a JS runtime; the app brings its own
    if extra_cache:
        cmd += ["--cache-dir", str(cache_dir())]
    return cmd


def _run(cmd, timeout=None):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    return p.returncode, p.stdout, p.stderr


def ytdlp_version():
    try:
        return _run([tool_status()["paths"]["yt-dlp"], "--version"], 20)[1].strip() or "?"
    except Exception:
        return "?"


def ffmpeg_version():
    p = tool_status()["paths"]["ffmpeg"]
    if not p:
        return "?"
    try:
        m = re.search(r"ffmpeg version (\S+)", _run([p, "-version"], 20)[1])
        return (m.group(1) if m else "?")[:24]
    except Exception:
        return "?"


def update_ytdlp(nightly):
    """Asks yt-dlp to update itself. A copy installed with pip or a package manager refuses, which is reported as 'managed'."""
    exe = tool_status()["paths"]["yt-dlp"]
    if not exe:
        return {"status": "failed", "message": "yt-dlp is not installed"}
    code, out, err = _run([exe, "--update-to", "nightly" if nightly else "stable"], 180)
    text = out + err
    clear_cache()
    low = text.lower()
    if "pip" in low or "package manager" in low:
        return {"status": "managed", "message": "This copy of yt-dlp is managed by pip or a package manager"}
    if code != 0:
        return {"status": "failed", "message": model.friendly_error(text)}
    if "updated yt-dlp" in low or "updating to" in low and "up to date" not in low:
        return {"status": "updated", "message": text.strip()[-200:]}
    return {"status": "current", "message": text.strip()[-200:]}


def clear_cache():
    shutil.rmtree(cache_dir(), ignore_errors=True)


def sites():
    """Every site yt-dlp supports, one name per site, cached until the next update."""
    f = data_dir() / "sites.txt"
    if f.exists():
        return f.read_text(encoding="utf-8").splitlines()
    code, out, _ = _run(_base() + ["--list-extractors"], 60)
    names = {}
    for line in out.splitlines():
        n = line.split(":")[0].split(" (")[0].strip()
        if n and not n.lower().startswith("generic"):
            names.setdefault(n.lower(), n)
    result = sorted(names.values(), key=str.lower)
    if result:
        f.write_text("\n".join(result), encoding="utf-8")
    return result


# ---------------------------------------------------------------- reading a link

_SITE_NAMES = {"Youtube": "YouTube", "Twitter": "X", "TikTok": "TikTok", "Vimeo": "Vimeo", "Reddit": "Reddit"}


def site_name(key):
    base = key or ""
    for suffix in ("Tab", "Playlist", "Search", "Clip"):
        base = base.removesuffix(suffix)
    return _SITE_NAMES.get(base) or base or key


def find_url(text):
    """Pulls the first link out of shared text: apps often send 'title + link'."""
    m = re.search(r"https?://\S+", text or "")
    if m:
        return m.group(0)
    m = re.match(r"^\s*((?:[\w-]+\.)+[a-z]{2,}/\S+)", text or "", re.I)  # "youtube.com/watch?v=..." without a scheme
    return "https://" + m.group(1) if m else None


def _codec(v):
    return "none" if v in (None, "", "none") else v


def _num(v):
    return v if isinstance(v, (int, float)) and v > 0 else None


def parse_info(j, url, info_file=None):
    """yt-dlp's JSON answer -> the small dict the UI works with."""
    formats = [{
        "id": str(f.get("format_id", "")), "ext": f.get("ext") or "", "height": f.get("height") or None, "width": f.get("width") or None,
        "fps": f.get("fps"), "vcodec": _codec(f.get("vcodec")), "acodec": _codec(f.get("acodec")),
        "size": _num(f.get("filesize")) or _num(f.get("filesize_approx")), "tbr": _num(f.get("tbr")), "abr": _num(f.get("abr")),
    } for f in (j.get("formats") or [])]
    is_pl = j.get("_type") == "playlist"
    raw = j.get("entries") or []

    def last_thumb(d):
        ts = (d or {}).get("thumbnails") or []
        return ts[-1].get("url") if ts else None

    thumb = j.get("thumbnail") or last_thumb(j) or (last_thumb(raw[0]) if raw and raw[0] else None)
    entries = []
    if is_pl:
        for i, e in enumerate(raw, 1):
            if not e:
                continue
            u = e.get("url") or e.get("webpage_url")
            if u and not u.startswith("http") and e.get("ie_key") == "Youtube":
                u = "https://www.youtube.com/watch?v=" + u
            entries.append({"index": i, "title": model.clean_title(e.get("title") or f"Item {i}"), "url": u,
                            "duration": e.get("duration"), "thumbnail": e.get("thumbnail") or last_thumb(e)})
    date = j.get("upload_date") or ""
    return {
        "url": url, "kind": "playlist" if is_pl else "video",
        "title": model.clean_title(j.get("title") or "Untitled"), "uploader": j.get("uploader") or j.get("channel") or "",
        "thumbnail": thumb, "seconds": j.get("duration") or 0, "date": f"{date[:4]}-{date[4:6]}-{date[6:]}" if len(date) == 8 else None,
        "site": site_name(j.get("extractor_key") or j.get("extractor") or ""), "formats": formats,
        "playlist_count": (j.get("playlist_count") or len(raw)) if is_pl else 0, "entries": entries,
        "info_file": None if is_pl else info_file,  # playlist entries still need their own analysis
    }


class _Failed(EngineError):
    """A failed yt-dlp run; `raw` is its whole error output, for deciding whether a login was the problem."""
    def __init__(self, msg, raw=""):
        super().__init__(msg)
        self.raw = raw


def _with_cookies(accounts, url, session):
    """A throwaway cookies file for ONE run (yt-dlp rewrites it, so every attempt gets its own) or None; the caller deletes it."""
    return accounts.temp_cookies(url) if session and accounts else None


def _login_error(accounts, url, e, session):
    """The same error, in plain login words when a login was the problem."""
    msg = accounts.explain(url, e.raw, session) if accounts else None
    return EngineError(msg) if msg else e


def get_info(url, accounts=None):
    """What a link offers. Anonymous first; only when that fails for want of a login AND an account exists is it repeated once with the account."""
    def attempt(session):
        ck = _with_cookies(accounts, url, session)
        try:
            # with a session, warnings stay on: "cookies are no longer valid" is only a warning, and it is how an expired session shows
            cmd = _base() + ["--dump-single-json", "--flat-playlist"] + ([] if ck else ["--no-warnings"]) + (["--cookies", str(ck)] if ck else []) + [url]
            code, out, err = _run(cmd, 120)
        finally:
            if ck:
                ck.unlink(missing_ok=True)
        if ck:
            accounts.note_failure(url, err, True)     # a dying session is marked even when this run worked
        if code != 0:
            raise _Failed(_info_error(err), err)
        return out

    def run(session):
        try:
            return attempt(session)
        except _Failed as e:
            from accounts import classify_failure
            if "isn't supported" in str(e) or not cache_dir().exists() or classify_failure(e.raw, session) is not None:
                raise
            clear_cache()  # stale helper data is the usual cause of a failure (not a login wall: a repeat would only be one more request)
            return attempt(session)
    session = False
    try:
        out = run(False)
    except _Failed as e:
        from accounts import retry_with_account
        if not retry_with_account(e.raw, accounts and accounts.has(url)):
            raise _login_error(accounts, url, e, False)
        session = True
        try:
            out = run(True)
        except _Failed as e2:
            raise _login_error(accounts, url, e2, True)
    # keep the full answer so the download can start from it (no second analysis); old ones are pruned.
    # Not with a session: yt-dlp copies matching cookies into the JSON, and they must never sit on disk unencrypted.
    info_file = None
    if not session:
        d = cache_dir().parent / "info"
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("*.json"):
            if time.time() - old.stat().st_mtime > INFO_MAX_AGE:
                old.unlink(missing_ok=True)
        f = d / f"{hashlib.md5(url.encode()).hexdigest()[:10]}-{int(time.time())}.json"
        f.write_text(out, encoding="utf-8")
        info_file = str(f)
    media = parse_info(json.loads(out), url, info_file)
    media["needs_login"] = session
    return media


def _info_error(err):
    msg = model.friendly_error(err)
    return "Couldn't read this link." if msg == "Download failed" else msg


def preview(url):
    """YouTube's oEmbed answers in well under a second; None for other sites (they wait for the full info)."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if not (host.endswith("youtube.com") or host == "youtu.be"):
        return None
    api = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
    with urllib.request.urlopen(api, timeout=5) as r:
        j = json.load(r)
    return {"title": model.clean_title(j.get("title") or "Untitled"), "uploader": j.get("author_name") or "",
            "thumbnail": j.get("thumbnail_url"), "site": "YouTube"}


# ---------------------------------------------------------------- downloading

_OF = re.compile(r"of\s+~?\s*([\d.]+\s*[KMGT]?i?B)")
_AT = re.compile(r"at\s+([\d.]+\s*[KMGT]?i?B/s)")
_ETA = re.compile(r"ETA\s+(\d+(?::\d+){1,2})")
_ERROR = re.compile(r"^ERROR:")


def _eta_seconds(text):
    secs = 0
    for p in text.split(":"):
        secs = secs * 60 + int(p)
    return secs


def kill_tree(proc):
    if proc.poll() is not None:
        return
    if WIN:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, creationflags=NO_WINDOW)
    else:
        proc.kill()


def run_download(url, o, out_dir, on_progress, on_proc, info_file=None, selection=None, cookies=None):
    """Runs yt-dlp once. Returns {files: [{path, index}], errors: {index: reason}, code, tail}.

    `selection` lists the playlist positions this run covers (used to attribute failures)."""
    files_txt = Path(tempfile.mkdtemp(prefix="md-")) / "files.txt"
    use_info = info_file and Path(info_file).exists() and time.time() - Path(info_file).stat().st_mtime < INFO_MAX_AGE and not o.playlist
    cmd = _base() + (["--cookies", str(cookies)] if cookies else []) + ["--newline", "--print-to-file", "after_move:%(playlist_index|0)s\t%(filepath)s", str(files_txt)]
    cmd += model.build_args(o, out_dir) + (["--load-info-json", info_file] if use_info else [url])
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                            bufsize=1, creationflags=NO_WINDOW)
    on_proc(proc)
    tracker = model.ProgressTracker(o.mode, o.items or None)
    tail, errors = [], {}
    for line in proc.stdout:
        line = line.rstrip("\n")
        tail = (tail + [line])[-80:]
        if _ERROR.match(line):
            errors[tracker.playlist_index or 0] = model.friendly_error(line)
        frac = tracker.feed(line)
        if frac is not None:
            m_of, m_at, m_eta = _OF.search(line), _AT.search(line), _ETA.search(line)
            on_progress({"fraction": frac, "speed": m_at.group(1) if m_at else None, "total": m_of.group(1) if m_of else None,
                         "eta": _eta_seconds(m_eta.group(1)) if m_eta else 0, "item": tracker.item, "part": tracker.part})
    code = proc.wait()
    files = []
    if files_txt.exists():
        for ln in files_txt.read_text(encoding="utf-8", errors="replace").splitlines():
            idx, _, path = ln.partition("\t")
            if path and os.path.isfile(path):
                files.append({"path": path, "index": int(idx) if idx.isdigit() else 0})
    shutil.rmtree(files_txt.parent, ignore_errors=True)
    return {"files": files, "errors": errors, "code": code, "tail": "\n".join(tail)}
