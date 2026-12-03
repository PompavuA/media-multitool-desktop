<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/final/mmd-horizontal-white.svg">
    <img src="logo/final/mmd-horizontal-black.svg" alt="Media MultiTool Desktop" width="420">
  </picture>
</p>

# Media MultiTool Desktop

A Windows desktop app for saving videos, audio and GIFs from [thousands of sites](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md), built on [yt-dlp](https://github.com/yt-dlp/yt-dlp). Dark by default, with a light theme.

**Free to download, use and change, for non-commercial use. Not for sale.** See [Licence](#licence).

## Screenshots

<p align="center">
  <img src="docs/screenshots/download.png" alt="The Download screen with a video loaded: format menus and options on the left, a summary and the Download button on the right" width="820"><br>
  <sub>Pick the exact format, trim, add subtitles or a custom name, and see what you'll get before you download.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/queue.png" alt="The Queue screen with a finished download in the history" width="820"><br>
  <sub>The queue and history: several downloads at once, with Show in Explorer, Open link again and Delete.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/settings.png" alt="The Settings screen with the day and night switch" width="820"><br>
  <sub>Settings, with the day and night switch.</sub>
</p>


https://github.com/user-attachments/assets/1d71e69f-5829-4902-98d6-cfc343f99f4f


<p align="center"><sub>The day and night switch turns the whole app from dark to light and back.</sub></p>

## What it does

- **Video, Audio or GIF** from a link, with the real choices that link offers: resolution (with file size), codec, container, frame rate, audio format and bitrate, GIF width, frame rate and loop.
- **Trim** a video or audio clip, **subtitles**, a **custom name**.
- **Playlists** two ways: *Batch* (one queue entry, items in order) or *Separate* (every video is its own download). Pick a range, and an own folder with its own name. A playlist item that fails is skipped, retried automatically, and reported at the end without failing the whole job. Failed items can be retried later.
- **Several links at once**: paste a list, one per line, and download them together.
- **A queue that runs several downloads at the same time** (1 to 6), with history, Show in Explorer, Open link again and Delete (to the Recycle Bin).
- **Settings**: save folders, subtitle defaults, speed limit, retries, proxy, IPv4, Stable or Nightly yt-dlp, and the day/night switch.
- **Info**: tool versions, *Update now*, and a searchable list of every supported site.
- **Accounts** (Instagram): for posts that only open when you are signed in. See [Accounts](#accounts-instagram) below.
- **Update notices**: Info shows the installed version, with *View releases on GitHub* (it becomes *Download x.y* and a red dot appears on Info when a newer release exists). Switch the check off in Settings ("Notify about new versions").

## Accounts (Instagram)

Some posts (age-restricted reels, for example) only open when you are signed in. **Settings, Accounts** connects one account per service (Instagram for now): either *Add account* (a separate window on instagram.com's own login page, which closes by itself once you are in) or *Import cookies instead* (a cookies.txt exported from your browser). To change account, *Sign out and delete* and add it again.

- **Ban risk.** Services like Instagram can ban or restrict an account that downloads too many videos. If you plan to download a lot, use a spare account. The app asks you to confirm this the first time you open Accounts. If an account is banned or restricted, the authors are not liable.
- **The account is a last resort.** Every Instagram link is tried without it first. Only if that fails because the post needs a login is it tried once with your account (and a link that needed it goes straight to it from then on). Other sites never get your cookies.
- **Where it is kept.** The session cookies are encrypted with Windows DPAPI for your Windows user, in the app's data folder, and are never logged or shown. yt-dlp gets a temporary copy for one run, deleted straight after. Your password goes to Instagram, not to this app.
- Wrong password? Instagram shows a captcha and then a logged-out page; if you close the sign-in window without a login, the app says so.

## Update notices

On start, at most once every 12 hours, the app asks GitHub for the latest release of this repository (no account, nothing else is sent) and ignores any failure. If it is newer than the installed version, Info gets a red dot and its button reads *Download x.y*. A final release counts as newer than its own `-test` build; test builds never count as an update. Turn it off in Settings ("Notify about new versions"); the Info button still opens the releases page.

## Run it from source

You need Windows 10 or 11 (with the WebView2 runtime, already part of Windows 11) and Python 3.11 or newer.

```bat
run.bat
```

The first run makes a private Python environment in `.venv`. Use `run.bat debug` to see a console with any errors.

## Build the app (.exe)

You need the same as above. Then:

```bat
build.bat
```

That is the whole build; it takes under a minute. It installs the build tools into `.venv`, runs [PyInstaller](https://pyinstaller.org), and leaves the app in `dist\`:

`dist\Media MultiTool Desktop\Media MultiTool Desktop.exe`

The whole `Media MultiTool Desktop` folder is the app (about 23 MB). Keep the exe inside it: the files next to it are part of the app.

To use it, double-click the exe. **Do not copy the exe out of its folder on its own: it needs the files beside it and will not start without them.** To move the app, or to run it on another PC, copy the whole `Media MultiTool Desktop` folder (zip it first if you like; make a shortcut to the exe if you want one on the desktop). There is no installer. Besides the app's data folder (below), the only thing it writes is one small per-user Windows entry that gives its notifications the app's name and icon. Add `nopause` (`build.bat nopause`) to close the window when it finishes.

The exe is **not** committed to the repository; `dist\` and `build\` are ignored by Git. To publish a build, zip the folder yourself and attach it to a GitHub release.

## First run: the tools it needs

yt-dlp does the downloading, ffmpeg joins and converts, and Deno lets yt-dlp read YouTube. They are not bundled, so the build stays small and always gets the current yt-dlp. On first start the app asks once to download whatever is missing (up to about 190 MB) from their official GitHub releases into its own folder:

- `%LOCALAPPDATA%\MediaDesktop` for the built exe,
- `%USERPROFILE%\.media-desktop` when run from source with the Microsoft Store version of Python (that version redirects `AppData`, which stops downloaded programs from starting),
- or the folder in the `MEDIA_DESKTOP_HOME` environment variable.

Nothing is installed system-wide. If ffmpeg or Deno are already on your `PATH`, those are used. yt-dlp is always the app's own copy, because that is the one that can update itself (about once a day, Stable or Nightly in Settings). It is always run with `--ignore-config`, so a config file of your own can't change what the app asks for.

Settings, history and the tools live in that same folder.

## Develop

```bat
.venv\Scripts\python -m unittest discover -s tests
node --test tests/model.test.js
.venv\Scripts\python src\app.py --dev 5190
```

The last command serves the UI and the same API over `http://127.0.0.1:5190/` (this machine only), so the interface can be tested in a normal browser against the real backend. `--dev` also lets the app use a yt-dlp from your `PATH` (set `MEDIA_DESKTOP_USE_PATH_YTDLP=1` to allow that in the normal app).

| Path | What it is |
|---|---|
| `src/app.py` | The window, the API the page calls, the dev server |
| `src/model.py` | Choices to yt-dlp arguments, progress parsing, playlist bookkeeping (pure, tested) |
| `src/engine.py` | Finds and downloads the tools, reads a link, runs one download, checks GitHub for a new release |
| `src/accounts.py` | Signed-in accounts: cookies.txt, DPAPI storage, the login-wall rules (pure parts tested) |
| `src/jobs.py` | The queue: concurrency, playlist retries, history |
| `src/prefs.py`, `src/winutil.py` | Saved settings; clipboard, Recycle Bin, Explorer, notifications |
| `ui/` | The interface. `model.js` holds the format and size logic (tested). `ui/img` holds the few logo files the app uses |
| `tests/` | Python and JavaScript tests |
| `design/mockup.html` | The approved design. `tools/make_index.py` builds `ui/index.html` from it |
| `logo/` | The full logo kit (see its README). `python tools/sync_logo.py` copies the files the app uses into `ui/img` |
| `run.bat`, `build.bat` | Run from source; build the exe |

## Releasing a new version

1. Raise `APP_VERSION` in `src/app.py`.
2. Run `build.bat`, then zip the `dist\Media MultiTool Desktop` folder.
3. On GitHub, make a new release whose tag matches (for example `v1.1.0`) and attach the zip.

Any release with a higher version than the installed one raises the red dot (compared as numbers: `1.10` is newer than `1.9`). Plain commits never trigger anything; only a published release does. Drafts and pre-releases are not offered by GitHub's "latest release", so they never show.

## Notes

- Downloading from some sites, YouTube included, may be against their terms of service. Use this for content you are allowed to save, for your own use.
- Media MultiTool Desktop does not include or modify yt-dlp, ffmpeg or Deno; it downloads and runs them. They have their own licences.
- Notifications come from "Media MultiTool Desktop" with the app icon. Clicking one opens the finished file, or its folder when there are several.
- Licence: free for non-commercial use, not for sale; see [Licence](#licence) below.

## Licence

Media MultiTool Desktop is **freeware**. Anyone can download it, use it, pass it on and change it, as long as it stays non-commercial. It is released under the [PolyForm Noncommercial License 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0) (the full text is in [`LICENSE`](LICENSE)). In plain words:

| You may | You may not |
|---|---|
| Download it and use it for free, for yourself, a hobby, study, teaching or a charity | **Sell it**, or charge for it, for access to it, or for a copy of it |
| Copy it and give it to others, unchanged, with the licence and the credit | Put it inside a product or service that is sold, or that makes money from ads, subscriptions or bundled installers |
| Change it for your own use, and share your changes under these same terms | Use it as part of running a business to earn money |
| Read the code and learn from it | Take the licence or the credit out, or present a changed copy as the official one |

The name "Media MultiTool Desktop" and its logo are not licensed for use: if you share a changed version, give it its own name and logo. If you want to use it commercially, ask first by opening an issue.

If this summary and `LICENSE` ever disagree, `LICENSE` is what counts. This is a plain-language guide, not legal advice.

yt-dlp, ffmpeg and Deno are not part of this project: the app only downloads and runs them, and they have their own licences. The libraries bundled in the Windows build are listed with their licences in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
