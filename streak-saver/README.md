# StreakSaver — download streak.tech into an offline copy

Two files. That's the whole tool.

| File | What it does |
|---|---|
| **`streak_saver.py`** | **The one program.** Logs in, downloads every page (menus, submenus, dropdown pages, dashboard), rewrites the links, and builds the offline index. |
| **`viewer.py`** | **Only opens** the downloaded site offline. Never downloads anything. |

```
streak-site/
├── index.html      ← start here
├── menus.html      ← menu / submenu / page tree
├── sitemap.html    ← every URL, incl. any that needed login
├── search.html     ← search all saved pages, offline
├── pages/…         ← the pages themselves
├── assets/…        ← css, js, images, fonts
└── _api/…          ← optional JSON snapshots (--save-api)
```

---

## Use it (Windows)

1. Install Python 3 once: <https://www.python.org/downloads/windows/>
   Tick **“Add python.exe to PATH”** during setup.
2. Double-click **`START-HERE-Windows.bat`** (first run installs the optional browser).
3. In the menu: **1** log in → **2** download everything → **3** open it.

Or without the .bat, in a terminal:

```bat
pip install playwright
python -m playwright install chromium

python streak_saver.py login      :: sign in once, saves session.json
python streak_saver.py crawl --zip
python streak_saver.py verify     :: proves every local link resolves

python viewer.py                  :: open the archive offline
```

`DOWNLOAD-ALL-Windows.ps1` does login → crawl → verify → open in one go.

---

## `streak_saver.py` — the downloader

```
python streak_saver.py                # no arguments = the menu
python streak_saver.py login          # log in once in a real browser
python streak_saver.py crawl          # download everything (resumable)
python streak_saver.py verify         # check the archive's links
python streak_saver.py demo           # self-test against a fake site, no internet
python streak_saver.py doctor         # check Python / Playwright / network
```

| Flag | Meaning |
|---|---|
| `-o, --out DIR` | output folder (default `streak-site`) |
| `--zip` | also create `streak-site.zip` |
| `--seed URL` | crawl an extra page first (e.g. your dashboard) |
| `--max-pages N` / `--max-depth N` | limits (default 5000 / 12) |
| `--delay S` | pause between pages (default 0.35 s) |
| `--include REGEX` / `--exclude REGEX` | restrict what is crawled |
| `--save-api` | also store JSON/XHR responses in `_api/` |
| `--keep-js` | keep the site's JavaScript (default: strip it so saved pages keep their content) |
| `--headed` | watch the browser work |
| `--no-menus` / `--no-scroll` | don't open dropdowns / don't scroll for lazy content |
| `--no-login` | only what is public |
| `--no-resume` | start from scratch |

### Why a browser login

The dashboard is rendered in JavaScript behind a session, so `login` opens a
normal Chromium window and **you** sign in — password, Google/SSO, 2FA and captcha
all work because you are driving. Only the session cookies are written to
`session.json` on your machine. Nothing is uploaded, and the tool never sees or
stores your password.

`session.json` is as sensitive as being logged in: keep it private and delete it
when you are done.

### What gets saved

* every same-host link: anchors, `data-href`/`onclick` routes, iframes, form
  actions, `<link>`, meta-refresh;
* **dropdowns and hover menus are opened before each page is captured**, so items
  that only exist after a click are found too;
* SPA hash routes (`/app#/deals/42`) and query variants (`?range=30d` vs `90d`)
  each become their own file instead of overwriting each other;
* CSS with `@import`/`url()` chains, fonts, `srcset`/`data-src` variants, inline
  `style="url(...)"`, `<style>` blocks;
* optional route mining inside downloaded JS bundles.

Crawls are **resumable**: Ctrl+C any time, run `crawl` again, saved pages are not
re-fetched. Logout, delete and OAuth endpoints are never crawled.

### Not saved

* POST-only results (saved filters, “generate report”) — crawl the resulting GET URL with `--seed`;
* JSON/XHR payloads unless you pass `--save-api`;
* live data — the archive is a snapshot.

---

## `viewer.py` — open it offline

```bat
python viewer.py                  :: find ./streak-site and open it
python viewer.py -o my-archive    :: a specific folder
python viewer.py --list           :: list the saved pages
python viewer.py --find invoice   :: search saved pages
```

It serves the folder on `127.0.0.1` and opens your browser, because pages opened
straight from `file://` are subject to browser rules that can hide content or
block relative links. Close the window (or Ctrl+C) to stop it.

You can also just double-click `streak-site/index.html` — it works, the viewer is
only nicer for pages that use iframes or stricter browser rules.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Playwright is not installed` | `pip install playwright` then `python -m playwright install chromium` |
| `Could not launch a browser` | install Google Chrome or Edge; it is used automatically |
| Many pages marked `AUTH` | `python streak_saver.py login` again, then `crawl` (it resumes) |
| Saved pages look empty | you used `--keep-js`; drop it |
| Site is slow / errors appear | `--delay 1`, or crawl with `--headed` and watch |
| Nothing found by the viewer | `python viewer.py -o <the folder you crawled into>` |

**Honest note:** use this for your own account and your own data, keep the request
rate low, and respect streak.tech's terms and any shutdown notice they publish.
It does not bypass authentication — it uses a session you create by logging in.

---

## Development (optional)

`streak_saver.py` is deliberately one flat file: standard library only, with
Playwright as the single optional dependency. Sections are marked with banner
comments (URL mapping, HTML rewriting, engines, crawler, reporting, CLI).

```bash
python -m unittest discover -s tests -t .   # 50 tests, no network needed
python streak_saver.py demo -o demo-site    # full pipeline against a fake site
python streak_saver.py verify -o demo-site
```

The tests import `streak_saver` and spin up the built-in fake streak.tech (login
form, cookie-gated dashboard, nested dropdowns, SPA hash routes, `@import` fonts,
`srcset`, downloads, a logout endpoint that must never be crawled). They cover
URL→file mapping (Windows-safe, query/hash variants), the HTML rewriter, CSS
rewriting, resume behaviour, page limits, robots handling and script stripping.
