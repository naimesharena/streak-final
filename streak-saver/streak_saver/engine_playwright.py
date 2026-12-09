"""Playwright engine: the real one, for a JavaScript-heavy authenticated app.

- opens a real browser so *you* can log in (password, OAuth, SSO, 2FA, captcha),
- saves the session so later runs do not need you,
- renders each page, expands menus, scrolls lazy content,
- records every asset (and optionally API/JSON responses),
- snapshots the rendered HTML for offline rewriting.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import urls as U
from .engine_static import PageResult
from .http_client import Fetcher

HARVEST_JS = r"""
() => {
  const out = new Set();
  const abs = (u) => { try { const x = new URL(u, location.href);
      if (x.protocol === 'http:' || x.protocol === 'https:') return x.href; } catch (e) {}
    return null; };
  document.querySelectorAll('a[href], area[href]').forEach(el => {
    const h = abs(el.getAttribute('href')); if (h) out.add(h);
  });
  document.querySelectorAll('[data-href],[data-url],[data-link],[data-route],[data-path]').forEach(el => {
    ['data-href','data-url','data-link','data-route','data-path'].forEach(a => {
      const v = el.getAttribute(a); if (!v) return; const h = abs(v); if (h) out.add(h); });
  });
  document.querySelectorAll('[onclick]').forEach(el => {
    const c = el.getAttribute('onclick') || '';
    const m = c.match(/(?:location(?:\.href)?\s*=|window\.open\(|router\.push\(|navigate\()\s*['"]([^'"]+)['"]/);
    if (m) { const h = abs(m[1]); if (h) out.add(h); }
  });
  document.querySelectorAll('form[action]').forEach(el => { const h = abs(el.action); if (h) out.add(h); });
  const assets = new Set();
  document.querySelectorAll('img[src],img[data-src],source[src],source[srcset],video[src],video[poster],audio[src],embed[src],object[data],link[href],script[src],input[type=image][src]').forEach(el => {
    ['src','data-src','poster','href','data','srcset'].forEach(a => {
      const v = el.getAttribute(a); if (!v) return;
      if (a === 'srcset') { v.split(',').forEach(p => { const u = abs(p.trim().split(/\s+/)[0]); if (u) assets.add(u); }); }
      else { const u = abs(v); if (u) assets.add(u); }
    });
  });
  document.querySelectorAll('[style*="url("]').forEach(el => {
    const s = el.getAttribute('style') || '';
    for (const m of s.matchAll(/url\((['"]?)([^'")]+)\1\)/g)) { const u = abs(m[2]); if (u) assets.add(u); }
  });
  try {
    for (const sheet of document.styleSheets) {
      let rules; try { rules = sheet.cssRules; } catch (e) { continue; }
      if (!rules) continue;
      for (const rule of rules) {
        const t = rule.cssText || '';
        for (const m of t.matchAll(/url\((['"]?)([^'")]+)\1\)/g)) { const u = abs(m[2]); if (u) assets.add(u); }
      }
    }
  } catch (e) {}
  return {links: [...out], assets: [...assets], title: document.title || ''};
}
"""

MENU_TRIGGER_SELECTOR = ", ".join([
    "[aria-haspopup='true']", "[aria-expanded]", "[data-toggle='dropdown']",
    "[data-bs-toggle='dropdown']", ".dropdown-toggle", "nav details:not([open]) > summary",
    "[role='menuitem'][aria-haspopup]", "button[aria-controls]",
])


class PlaywrightEngine:
    name = "playwright"

    def __init__(self, cfg, log=print):
        self.cfg = cfg
        self.log = log
        self._pw = None
        self.browser = None
        self.context = None
        self.page = None
        self.api_urls: list[str] = []
        self.landing_url: str | None = None
        self.api_saved = 0
        self.fetcher = Fetcher(cfg.user_agent, None, cfg.ignore_tls_errors)

    # ------------------------------------------------------------------ startup
    def start(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - depends on user machine
            raise SystemExit(
                "Playwright is not installed.\n"
                "  Run:  pip install playwright  &&  python -m playwright install chromium\n"
                "  Or re-run with --engine static to use the no-browser crawler."
            ) from exc
        self._pw = sync_playwright().start()
        args = ["--disable-blink-features=AutomationControlled", "--disable-dev-shm-usage"]
        if self.cfg.ignore_tls_errors:
            args.append("--ignore-certificate-errors")
        launch: dict = {
            "headless": self.cfg.headless,
            "args": args,
            "viewport": {"width": 1440, "height": 900},
            "user_agent": self.cfg.user_agent,
        }
        errors = []
        for kwargs in (
            {**launch, "channel": "chrome"},
            {**launch, "channel": "msedge"},
            launch,
        ):
            try:
                self.browser = self._pw.chromium.launch(**kwargs)
                self.log(f"  browser: {kwargs.get('channel', 'bundled chromium')}")
                break
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{kwargs.get('channel', 'bundled')}: {str(exc).splitlines()[0]}")
        if self.browser is None:
            raise SystemExit(
                "Could not launch a browser. Tried Chrome, Edge and Playwright's Chromium.\n  "
                + "\n  ".join(errors)
                + "\n  Fix: install Google Chrome, or run: python -m playwright install chromium"
            )
        context_args: dict = {
            "viewport": {"width": 1440, "height": 900},
            "user_agent": self.cfg.user_agent,
            "ignore_https_errors": self.cfg.ignore_tls_errors,
            "locale": "en-US",
        }
        if self.cfg.session_file.exists():
            try:
                context_args["storage_state"] = str(self.cfg.session_file)
                self.log("  session: reusing saved login state")
            except Exception:  # noqa: BLE001
                pass
        self.context = self.browser.new_context(**context_args)
        self.context.set_default_timeout(self.cfg.timeout_ms)
        self.page = self.context.new_page()
        self.page.on("request", self._on_request)
        self._sync_cookies()

    def _on_request(self, request) -> None:
        try:
            if request.resource_type in ("xhr", "fetch"):
                url = request.url
                if len(self.api_urls) < 400 and url not in self.api_urls:
                    self.api_urls.append(url)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ session
    def _sync_cookies(self) -> None:
        try:
            cookies = self.context.cookies()
        except Exception:  # noqa: BLE001
            return
        self.fetcher.jar.clear()
        self.fetcher._add_cookies(cookies)

    def load_session(self) -> bool:
        if not self.cfg.session_file.exists():
            return False
        ok = self._logged_in_check(self.cfg.start_urls[0])
        if ok:
            self.log("  session: still logged in")
        return ok

    def save_session(self) -> None:
        try:
            self.cfg.session_file.parent.mkdir(parents=True, exist_ok=True)
            self.context.storage_state(path=str(self.cfg.session_file))
            self.log(f"  session saved -> {self.cfg.session_file}")
        except Exception as exc:  # noqa: BLE001
            self.log(f"  ! could not save session: {exc}")

    def cookies(self) -> list[dict]:
        try:
            return self.context.cookies()
        except Exception:  # noqa: BLE001
            return []

    def close(self) -> None:
        for closer in (lambda: self.context and self.context.close(),
                       lambda: self.browser and self.browser.close(),
                       lambda: self._pw and self._pw.stop()):
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ login
    def _logged_in_check(self, url: str) -> bool:
        page = self.page
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.timeout_ms)
            page.wait_for_timeout(1500)
            return self._is_logged_in(page)
        except Exception:  # noqa: BLE001
            return False

    def _is_logged_in(self, page) -> bool:
        cfg = self.cfg
        if cfg.logged_in_selector:
            try:
                if page.locator(cfg.logged_in_selector).count() > 0:
                    return True
            except Exception:  # noqa: BLE001
                pass
        try:
            body = (page.inner_text("body")[:20000] or "").lower()
        except Exception:  # noqa: BLE001
            body = ""
        if not body.strip():
            return False
        for hint in cfg.logged_in_text:
            if hint.lower() in body:
                return True
        login_markers = ("sign in to", "log in to", "enter your password", "forgot password",
                         "welcome back", "sign in with")
        has_password = False
        try:
            has_password = page.locator("input[type=password]").count() > 0
        except Exception:  # noqa: BLE001
            pass
        if has_password and any(m in body for m in login_markers):
            return False
        if has_password and not any(h.lower() in body for h in cfg.logged_in_text):
            return False
        return True

    def login_flow(self) -> bool:
        """Open a real browser, let the user log in, save the session."""
        cfg = self.cfg
        self.log("\n  A browser window will open. Log in to streak.tech normally")
        self.log("  (password, Google, SSO, 2FA — all fine). The tool only stores the session")
        self.log("  cookies in session.json on your machine.")
        try:
            self.page.goto(cfg.login_url, wait_until="domcontentloaded", timeout=cfg.timeout_ms)
        except Exception as exc:  # noqa: BLE001
            self.log(f"  ! could not open {cfg.login_url}: {exc}")
            try:
                self.page.goto(cfg.start_urls[0], wait_until="domcontentloaded")
            except Exception:  # noqa: BLE001
                return False
        self.log("\n  Waiting for you to finish logging in... (up to 15 minutes)")

        deadline = time.time() + 900
        last_report = 0.0
        while time.time() < deadline:
            try:
                if self.page.is_closed():
                    break
                url = self.page.url
            except Exception:  # noqa: BLE001
                break
            landed = urlsplit(url)
            on_login = any(word in (landed.path + landed.fragment).lower()
                           for word in ("login", "log-in", "signin", "sign-in", "auth"))
            if not on_login and landed.hostname and "streak" in landed.hostname:
                if self._is_logged_in(self.page):
                    self.landing_url = url
                    self.save_session()
                    self.log(f"\n  logged in - landed on {url}")
                    return True
            if time.time() - last_report > 20:
                last_report = time.time()
                self.log(f"  ... still waiting (current page: {url[:90]})")
            self.page.wait_for_timeout(1000)
        self.log("\n  ! login was not detected in time.")
        self.log("    If you did log in, you can still crawl: the browser session is still open.")
        return False

    # ------------------------------------------------------------------ fetching
    def _prepare_page(self) -> None:
        page = self.page
        try:
            page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(500)   # let the router paint after networkidle
        for steps in range(max(1, self.cfg.scroll_steps)):
            try:
                page.mouse.wheel(0, 2000)
                page.wait_for_timeout(350)
            except Exception:  # noqa: BLE001
                break
        try:
            page.evaluate("window.scrollTo(0, 0)")
        except Exception:  # noqa: BLE001
            pass

    def _expand_menus(self) -> int:
        if not (self.cfg.expand_menus or self.cfg.click_menus):
            return 0
        page = self.page
        opened = 0
        try:
            triggers = page.locator(MENU_TRIGGER_SELECTOR)
            count = min(triggers.count(), 40)
        except Exception:  # noqa: BLE001
            return 0
        for i in range(count):
            try:
                trigger = triggers.nth(i)
                if not trigger.is_visible():
                    continue
                if self.cfg.click_menus:
                    trigger.click(timeout=1200, no_wait_after=True)
                else:
                    trigger.hover(timeout=1200)
                page.wait_for_timeout(220)
                opened += 1
            except Exception:  # noqa: BLE001
                continue
        if self.cfg.click_menus:
            try:
                page.keyboard.press("Escape")
            except Exception:  # noqa: BLE001
                pass
        return opened

    def _save_api_bodies(self, page_url: str) -> None:
        if not self.cfg.save_api:
            return
        budget = max(0, 200 - self.api_saved)
        for url in list(self.api_urls)[:budget]:
            if not self.is_api_interesting(url):
                continue
            try:
                response = self.context.request.get(url, timeout=15000)
                if not response.ok:
                    continue
                content_type = response.headers.get("content-type", "")
                if "json" not in content_type:
                    continue
                body = response.body()
                rel = U.asset_relpath(url, prefix="_api")
                if not rel.endswith(".json"):
                    rel += ".json"
                target = self.cfg.out_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
                self.api_saved += 1
            except Exception:  # noqa: BLE001
                continue

    @staticmethod
    def is_api_interesting(url: str) -> bool:
        low = url.lower()
        if any(x in low for x in ("/log", "analytics", "sentry", "hotjar", "segment.io", "google",
                                  "doubleclick", "clarity", "mixpanel", "intercom", "stripe.com")):
            return False
        return bool(re.search(r"/(api|graphql|rest|v\d|rpc)/", low)) or ".json" in low

    def fetch_page(self, url: str, referer: str | None = None) -> PageResult:
        page = self.page
        self.api_urls.clear()
        status = 0
        final_url = url
        html = ""
        for attempt in range(self.cfg.retries + 1):
            try:
                response = page.goto(url, wait_until="domcontentloaded",
                                     timeout=self.cfg.timeout_ms, referer=referer)
                status = response.status if response else 200
                final_url = page.url
                if status and status >= 400 and attempt < self.cfg.retries:
                    page.wait_for_timeout(800)
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                if attempt >= self.cfg.retries:
                    try:
                        html = page.content()
                        final_url = page.url
                        status = status or 200
                    except Exception:  # noqa: BLE001
                        return PageResult(url, url, 0, "", "", [], [], {})
                else:
                    page.wait_for_timeout(900)
        self._prepare_page()
        clicked = self._expand_menus()
        if clicked and self.cfg.verbose:
            self.log(f"    expanded {clicked} menu trigger(s)")
        harvest = {}
        try:
            harvest = page.evaluate(HARVEST_JS) or {}
        except Exception:  # noqa: BLE001
            pass
        try:
            html = page.content()
        except Exception:  # noqa: BLE001
            pass
        title = harvest.get("title") or ""
        if not title:
            try:
                title = page.title()
            except Exception:  # noqa: BLE001
                title = ""
        self._sync_cookies()
        self._save_api_bodies(final_url)
        headers = {}
        try:
            headers = {"content-type": "text/html; charset=utf-8"}
        except Exception:  # noqa: BLE001
            pass
        return PageResult(
            url=url, final_url=final_url, status=status or 200, html=html, title=title,
            links=list(harvest.get("links") or []),
            assets=list(harvest.get("assets") or []),
            headers=headers,
        )

    def after_load(self, result: PageResult) -> PageResult:
        return result

    def get_asset(self, url: str, referer: str | None = None):
        return self.fetcher.get(url, referer=referer or self.cfg.start_urls[0])
