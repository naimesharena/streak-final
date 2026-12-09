# streak-final

Personal **offline archive of streak.tech** (the site is shutting down), including
the pages behind the login and the dashboard.

Two files do everything, in [`streak-saver/`](streak-saver/README.md):

| File | Purpose |
|---|---|
| `streak_saver.py` | the downloader — login, crawl every menu/submenu/page, build the offline site |
| `viewer.py` | opens the downloaded site offline (and nothing else) |

(`START-HERE-Windows.bat` is the one-click launcher for those two.)

## Quick start (Windows)

1. Install Python 3 and tick *“Add python.exe to PATH”* — <https://www.python.org/downloads/windows/>
2. Double-click **`streak-saver/START-HERE-Windows.bat`** (first run installs the optional browser)
3. Menu: **1** log in → **2** download everything → **3** open it

Or in a terminal:

```bat
python streak_saver.py login
python streak_saver.py crawl --zip
python streak_saver.py verify
python viewer.py
```

`python streak_saver.py` with no arguments shows the menu. The result is a
self-contained `streak-site/` folder: `index.html` to start, `menus.html` for the
menu tree, `sitemap.html` for every URL (including any that needed login) and
`search.html` for offline search. No internet or server needed.

## How it works

`login` opens a real Chromium window so you sign in yourself (password, Google/SSO,
2FA all work) and saves only the session cookies to `session.json`. The crawler then
renders every page in that session, opens dropdown/hover menus before capturing,
saves each page as HTML with relative local links, downloads CSS (incl. `@import`
chains), JS, images, `srcset` variants and fonts, and generates the
index/menu/sitemap/search layer. `verify` proves every local link resolves, and
`demo` runs the whole pipeline against a built-in fake site with no network.

See [`streak-saver/README.md`](streak-saver/README.md) for flags, coverage limits
and troubleshooting.
