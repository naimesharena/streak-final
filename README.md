# streak-final

Personal **offline archive of streak.tech** (the site is shutting down), including
the pages behind the login and the dashboard.

Everything lives in [`streak-saver/`](streak-saver/README.md).

## Quick start (Windows)

1. Install Python 3 and tick *“Add python.exe to PATH”* — <https://www.python.org/downloads/windows/>
2. Double-click **`streak-saver/START-HERE-Windows.bat`** (first run installs everything)
3. In the menu: **1** = log in, **2** = download everything, **3** = open the result

Or run `streak-saver/DOWNLOAD-ALL-Windows.ps1` to do login → crawl → verify → open in one go.

The result is a self-contained `streak-site/` folder: open `index.html`, and use
`menus.html` for the menu/submenu tree, `sitemap.html` for every URL (including any
that needed login) and `search.html` for offline search. No internet or server needed.

## How it works

`streak-saver login` opens a real Chromium window so you sign in yourself (password,
Google/SSO, 2FA all work) and saves only the session cookies to `session.json`.
The crawler then renders every page in that session, opens dropdown/hover menus
before capturing, saves each page as HTML with relative local links, downloads CSS
(incl. `@import` chains), JS, images, `srcset` variants and fonts, and generates the
index/menu/sitemap/search layer.

Pure standard library core; Playwright is only needed for the logged-in rendering.
`streak-saver demo` + `streak-saver verify` prove the pipeline offline (49 tests).

See [`streak-saver/README.md`](streak-saver/README.md) for all flags, coverage limits
and troubleshooting.
