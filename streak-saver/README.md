# StreakSaver — offline archive of streak.tech

Downloads **streak.tech** — including the pages behind the login/dashboard — into a
folder you can browse **completely offline**. Every menu, dropdown, submenu and
sub-page that gets discovered is saved as its own HTML file, with CSS, JS, images
and fonts rewritten to local relative paths, plus an index, a menu tree, a full
sitemap and offline search.

Built for the situation "the site is shutting down and I want my own copy".

```
streak-site/
├── index.html          ← open this first
├── menus.html          ← menu / submenu / page tree
├── sitemap.html        ← every URL seen, incl. pages that needed login
├── search.html         ← offline search over every saved page
├── pages/…             ← the saved pages, mirroring the site's URL paths
├── assets/…            ← css, js, images, fonts
├── _api/…              ← (optional) JSON responses captured while crawling
└── README.md
```

---

## Windows: three steps

1. **Install Python 3** (once): <https://www.python.org/downloads/windows/>
   During setup, tick **“Add python.exe to PATH”**.
2. **Double-click `START-HERE-Windows.bat`.**
   First run creates a private environment (`.venv`) and downloads Chromium.
3. In the menu press **`1`** (log in), then **`2`** (download everything), then **`3`** to open it.

That's it. The archive is the `streak-site` folder — copy it to a USB stick, a
cloud drive, anywhere. It needs no internet and no server.

> Prefer a single clickable run for the whole thing? After the first setup, run
> `DOWNLOAD-ALL-Windows.ps1` (right-click → *Run with PowerShell*). It logs in,
> crawls, verifies and opens the result.

---

## Why a browser login

The dashboard is client-side rendered and sits behind an authenticated session.
`streak-saver login` opens a normal Chromium window; **you** sign in (password,
Google/SSO, 2FA and captcha all work because you are driving). The tool only
saves the resulting session cookies to `session.json` and reuses them, so the
crawl can render the dashboard exactly as you see it.

* `session.json` is as sensitive as being logged in — **keep it private**, delete
  it when you are done (`streak-saver` never uploads it anywhere).
* Sessions expire; if a re-run suddenly reports many `AUTH` pages, just log in again.

---

## Commands

```
streak-saver menu                     # interactive menu (what the .bat opens)
streak-saver login                    # log in once, save session.json
streak-saver crawl                    # download everything (resumes automatically)
streak-saver crawl --keep-js          # keep the site's JS instead of stripping it
streak-saver crawl --save-api         # also capture JSON/XHR responses to _api/
streak-saver crawl --seed <URL>       # crawl an extra page first (e.g. your dashboard)
streak-saver verify  -o streak-site   # prove every local link resolves
streak-saver build   -o streak-site   # rebuild index/menus/sitemap after a crawl
streak-saver demo                     # self-test against a built-in fake site
streak-saver doctor                   # check Python, Playwright, browser, network
```

Useful flags for `crawl`:

| Flag | Meaning |
|---|---|
| `-o, --out DIR` | output folder (default `streak-site`) |
| `--max-pages N` | stop after N pages (default 5000) |
| `--max-depth N` | link depth limit (default 12) |
| `--delay S` | pause between pages (default 0.35 s — please keep it polite) |
| `--include REGEX` / `--exclude REGEX` | restrict which URLs are crawled |
| `--headed` | watch the browser work |
| `--no-menus` | don't open dropdowns/hover menus |
| `--no-scroll` | don't scroll to trigger lazy content |
| `--no-login` | crawl only what is public |
| `--no-resume` | start from scratch instead of continuing |
| `--zip` | also produce `streak-site.zip` |

Everything is resumable: stop with Ctrl+C at any time and run the crawl again —
saved pages are not re-downloaded.

---

## What is covered

* every same-host link found in anchors, buttons with `data-href`/`onclick`,
  `iframe`s, form actions, `<link rel=…>`, meta-refresh targets;
* dropdown/hover menus are **opened before** the page is captured, so menu items
  that only exist after a click are discovered too;
* SPA hash routes (`/app#/deals/42`) get their own file each;
* query-string variants (`/reports?range=30d` vs `?range=90d`) are kept as
  separate files instead of overwriting each other;
* lazy images (`srcset`, `data-src`), inline `style="url(...)"`, `<style>` blocks
  and CSS `@import`/`url()` chains (fonts included);
* optional route mining inside downloaded JS bundles (`/deals/...` style literals);
* each saved page gets a small notice bar linking back to Home / Menus / All pages.

## What is *not* saved

* **POST-only results** (saved filters, "generate report" actions) — crawl the
  resulting GET URL instead, or use `--seed`;
* **file downloads** behind the dashboard (attachments, CSV exports) unless the
  link is a normal `<a href>` — switch on `--save-api` for JSON endpoints;
* **live data** — the archive is a snapshot; numbers won't update;
* **logout/delete/OAuth endpoints** are deliberately never crawled.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Playwright is not installed` | `pip install playwright` then `python -m playwright install chromium` |
| `Could not launch a browser` | install Google Chrome (or Edge); the tool uses it automatically |
| Many pages marked `AUTH` | run `streak-saver login` again, then `streak-saver crawl` |
| Pages look empty | you used `--keep-js`; drop it (default strips JS so captured content stays visible) |
| Screenshot-ish layout breaks | the site may need its own fonts from a blocked CDN; check `verify` output |
| Corporate proxy/VPN blocks the site | `streak-saver doctor` tells you exactly what fails |
| Site shows a captcha mid-crawl | slow down with `--delay 2` or crawl in `--headed` mode |

## Honest note

This is a personal-archive tool: use it for **your own account and your own data**,
keep the request rate low, and respect streak.tech's terms and any notice they
publish about the shutdown. It does not bypass authentication — it uses a session
*you* create by logging in yourself.

---

## For developers

Pure standard-library core, no runtime dependencies; Playwright is optional.

```
streak_saver/
├── cli.py            commands + interactive menu
├── config.py         all settings
├── crawler.py        queue, dedupe, asset registry, resume state
├── engine_static.py  stdlib engine (no JS) — also used by the tests
├── engine_playwright.py  real browser: login, menu expansion, capture
├── htmlproc.py       forgiving HTML parser/serialiser + link rewriting
├── urls.py           normalisation, URL → file mapping, filters
├── report.py         index / menus / sitemap / search generation
├── verify.py         offline link checker
└── http_client.py    cookie-aware HTTP with TLS/gzip handling
```

```bash
python -m unittest discover -s tests -t .     # 49 tests, no network needed
python -m streak_saver demo -o demo-site      # end-to-end against a fake site
python -m streak_saver verify -o demo-site
```

Tests run a local fake "streak.tech" (login form, cookie-gated dashboard, nested
menus, SPA hash routes, CSS `@import`, `srcset`, …) so the whole pipeline is
covered without touching the real site.
