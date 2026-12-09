"""The crawler: queue, dedupe, asset registry, rewriting and state."""

from __future__ import annotations

import json
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import htmlproc, report
from . import urls as U
from .config import Config
from .http_client import decode_body

ROUTE_RE = re.compile(
    r"""[\"'](/(?:app|dashboard|dash|home|settings|reports?|deals?|pipelines?|tasks?|boxes|"""
    r"""contacts?|companies?|users?|teams?|analytics|inbox|mail|docs?|wiki|calendar|projects?|"""
    r"""boards?|integrations?|billing|account|profile|admin|help|kb|magic|fields?|stages?|"""
    r"""automations?|workflows?|files?|notes?|search)(?:/[A-Za-z0-9._~-]+){0,4})[\"']""" ,
    re.I,
)


@dataclass
class PageRecord:
    url: str
    relpath: str
    title: str = ""
    status: int = 0
    depth: int = 0
    discovered_from: str = ""
    kind: str = "page"          # page | asset-only | blocked | error
    assets: int = 0
    error: str = ""
    ts: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {
            "url": self.url, "file": "pages/" + self.relpath, "title": self.title,
            "status": self.status, "depth": self.depth, "from": self.discovered_from,
            "kind": self.kind, "assets": self.assets, "error": self.error,
        }


class Saver:
    def __init__(self, cfg: Config, engine, log=print):
        self.cfg = cfg
        self.engine = engine
        self.log = log
        self.pages: dict[str, PageRecord] = {}
        self.assets: dict[str, str] = {}          # canonical url -> relpath
        self._asset_lock = threading.RLock()
        self._inflight: dict[str, threading.Event] = {}
        self.queue: list[tuple[str, int, str]] = []
        self.queued: dict[str, int] = {}
        self.asset_bytes = 0
        self.asset_count = 0
        self.asset_failures: list[str] = []
        self.blocked: list[str] = []
        self.started = time.time()
        self.robots = None
        self._seen_route_stubs: set[str] = set()

    # ------------------------------------------------------------------ helpers
    @property
    def state_file(self) -> Path:
        return self.cfg.state_dir / "state.json"

    def is_internal(self, url: str) -> bool:
        return U.host_allowed(U.info(url).host, self.cfg.allowed_hosts)

    def page_relpath(self, url: str) -> str:
        return U.page_relpath(url)

    # ------------------------------------------------------------------ state
    def load_state(self) -> None:
        if not self.cfg.resume or not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text("utf-8"))
        except (OSError, ValueError):
            return
        for item in data.get("pages", []):
            rel = item.get("file", "").removeprefix("pages/")
            if rel and (self.cfg.pages_dir / rel).exists():
                rec = PageRecord(
                    url=item["url"], relpath=rel, title=item.get("title", ""),
                    status=item.get("status", 200), depth=item.get("depth", 0),
                    kind=item.get("kind", "page"), assets=item.get("assets", 0),
                )
                self.pages[U.canonical_key(rec.url)] = rec
        for url, rel in data.get("assets", {}).items():
            if (self.cfg.out_dir / rel).exists():
                self.assets[url] = rel
        if self.pages:
            self.log(f"  resuming: {len(self.pages)} pages and {len(self.assets)} assets already saved")

    def save_state(self) -> None:
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "start_urls": self.cfg.start_urls,
            "pages": [rec.as_dict() for rec in self.pages.values()],
            "assets": self.assets,
            "blocked": self.blocked,
            "failed_assets": self.asset_failures[:500],
        }
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False), "utf-8")
        tmp.replace(self.state_file)

    # ------------------------------------------------------------------ robots
    def init_robots(self) -> None:
        if not self.cfg.robots:
            return
        try:
            from urllib.robotparser import RobotFileParser

            fetcher = self.engine.fetcher
            base = urlsplit(self.cfg.start_urls[0])
            resp = fetcher.get(f"{base.scheme}://{base.netloc}/robots.txt")
            if resp and resp.status == 200:
                parser = RobotFileParser()
                parser.parse(decode_body(resp.body, resp.headers.get("content-type")).splitlines())
                self.robots = parser
                if not parser.can_fetch(self.cfg.user_agent, self.cfg.start_urls[0]):
                    self.log("  ! robots.txt disallows the start URL; continuing anyway "
                             "(this is a personal archive of a site that is shutting down)")
        except Exception as exc:  # noqa: BLE001 - robots must never break a crawl
            if self.cfg.verbose:
                self.log(f"  robots.txt unavailable: {exc}")

    def allowed_by_robots(self, url: str) -> bool:
        if not self.robots:
            return True
        try:
            return self.robots.can_fetch(self.cfg.user_agent, url)
        except Exception:  # noqa: BLE001
            return True

    # ------------------------------------------------------------------ queue
    def enqueue(self, url: str, depth: int, source: str = "") -> bool:
        norm = U.normalize(url)
        if not norm:
            return False
        if not self.is_internal(norm):
            return False
        if U.should_skip_page(norm, self.cfg.exclude_patterns):
            return False
        if self.cfg.include_patterns and not any(re.search(p, norm, re.I) for p in self.cfg.include_patterns):
            return False
        key = U.canonical_key(norm)
        if key in self.pages or key in self.queued:
            return False
        if U.info(norm).is_asset:
            return False
        if depth > self.cfg.max_depth:
            return False
        self.queued[key] = depth
        self.queue.append((norm, depth, source))
        return True

    # ------------------------------------------------------------------ assets
    def asset(self, url: str, kind: str = "asset") -> str | None:
        """Download an asset (once) and return its path relative to the output root."""
        norm = U.normalize(url)
        if not norm:
            return None
        if not self.is_internal(norm) and not self.cfg.download_external_assets:
            return None
        key = U.canonical_key(norm)
        with self._asset_lock:
            if key in self.assets:
                return self.assets[key]
            event = self._inflight.get(key)
            if event is None:
                event = threading.Event()
                self._inflight[key] = event
                owner = True
            else:
                owner = False
        if not owner:
            event.wait(timeout=self.cfg.timeout_ms / 1000 + 30)
            with self._asset_lock:
                return self.assets.get(key)
        try:
            rel = self._download_asset(norm, kind)
            with self._asset_lock:
                if rel:
                    self.assets[key] = rel
                else:
                    self.asset_failures.append(norm)
                return rel
        finally:
            with self._asset_lock:
                self._inflight.pop(key, None)
            event.set()

    def _download_asset(self, url: str, kind: str) -> str | None:
        resp = None
        for attempt in range(self.cfg.retries + 1):
            resp = self.engine.get_asset(url, referer=self.cfg.start_urls[0])
            if resp and resp.status == 200:
                break
            if resp and resp.status in (401, 403, 404, 410):
                break
            time.sleep(0.4 * (attempt + 1))
        if resp is None or resp.status != 200 or not resp.body:
            if resp and resp.status in (401, 403):
                with self._asset_lock:
                    self.blocked.append(url)
            return None
        relpath = U.asset_relpath(url)
        ctype = resp.content_type
        if not relpath.rpartition(".")[2] or relpath.endswith(".bin"):
            relpath = relpath[: -len(".bin")] if relpath.endswith(".bin") else relpath
            relpath += htmlproc.guess_asset_extension(url, ctype)
        if ctype == "text/css" or relpath.endswith(".css"):
            css = decode_body(resp.body, resp.headers.get("content-type"))
            rewritten, _ = htmlproc.rewrite_css(css, url, self, relpath)
            data = rewritten.encode("utf-8")
        elif ctype == "text/html" or relpath.endswith((".html", ".htm")):
            # asset link that turned out to be a page: hand it to the crawler
            self.enqueue(url, 1, "asset-link")
            return None
        else:
            data = resp.body
        target = self.cfg.out_dir / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        with self._asset_lock:
            self.asset_count += 1
            self.asset_bytes += len(data)
        return relpath

    def prefetch_assets(self, urls: list[str]) -> None:
        urls = [u for u in dict.fromkeys(urls) if u]
        if not urls:
            return
        if self.cfg.workers <= 1:
            for url in urls:
                self.asset(url)
            return
        with ThreadPoolExecutor(max_workers=self.cfg.workers, thread_name_prefix="asset") as pool:
            list(pool.map(self.asset, urls))

    # ------------------------------------------------------------------ pages
    def fetch_with_retry(self, url: str, referer: str | None = None):
        result = None
        for attempt in range(self.cfg.retries + 1):
            result = self.engine.fetch_page(url, referer=referer)
            if result.ok or result.status in (301, 302, 401, 403, 404, 410):
                return result
            time.sleep(0.6 * (attempt + 1))
        return result

    def process_page(self, url: str, depth: int, source: str) -> PageRecord:
        key = U.canonical_key(url)
        relpath = self.page_relpath(url)
        record = PageRecord(url=url, relpath=relpath, depth=depth, discovered_from=source)
        self.pages[key] = record          # placeholder: stops the page queueing itself
        self._current_depth = depth
        if not self.allowed_by_robots(url):
            record.kind, record.error = "blocked", "robots.txt"
            self.blocked.append(url)
            self.pages[key] = record
            return record

        result = self.fetch_with_retry(url, referer=source or None)
        if result is None:
            record.kind, record.error = "error", "no response (network/TLS)"
            self.pages[key] = record
            return record
        record.status = result.status
        if result.status in (401, 403):
            record.kind, record.error = "blocked", f"HTTP {result.status} (needs login or forbidden)"
            self.blocked.append(url)
            self.pages[key] = record
            self.log(f"  ! {result.status} {url}  (not logged in?)")
            return record
        if not result.ok:
            record.kind, record.error = "error", f"HTTP {result.status}"
            self.pages[key] = record
            return record
        if result.final_url and U.canonical_key(result.final_url) != key:
            redirected = U.normalize(result.final_url)
            if redirected and self.is_internal(redirected) and "login" in redirected.lower():
                record.kind, record.error = "blocked", "redirected to login"
                self.blocked.append(url)
                self.pages[key] = record
                return record

        # dynamic rendering: wait for the app to paint links, hover menus, record XHR
        result = self.engine.after_load(result)
        record.title = (result.title or "").strip()[:300]

        # collect everything the page references
        page_url = result.final_url or url
        links = list(dict.fromkeys(result.links))
        assets = list(dict.fromkeys(result.assets))
        internal_pages, external_links = [], []
        for link in links:
            norm = U.normalize(link, base=page_url)
            if not norm:
                continue
            if self.is_internal(norm):
                if not U.info(norm).is_asset:
                    internal_pages.append(norm)
                else:
                    assets.append(norm)
            else:
                external_links.append(norm)
        self.prefetch_assets([a for a in assets if a])

        # rewrite the saved copy (paths are relative to the output root)
        out_relpath = "pages/" + relpath
        html_text, stats, more = htmlproc.rewrite_document(
            result.html, page_url, out_relpath, self,
            forms_to="_forms.html",
            drop_scripts=self.cfg.drop_scripts,
        )
        for extra in more:
            if not self.is_internal(extra):
                continue
            if U.info(extra).is_asset:
                assets.append(extra)
            else:
                internal_pages.append(extra)
        html_text = report.inject_banner(
            html_text, title=record.title or U.info(url).path,
            original_url=page_url, relpath=out_relpath,
        )
        target = self.cfg.pages_dir / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html_text, "utf-8")
        record.assets = stats.assets
        record.kind = "page"

        for link in internal_pages:
            self.enqueue(link, depth + 1, source=url)
        # external links stay as live absolute URLs in the saved pages

        # SPA route discovery from bundles (optional)
        if self.cfg.discover_routes:
            self._discover_routes(page_url, depth)

        self.pages[key] = record
        return record

    def _discover_routes(self, page_url: str, depth: int) -> None:
        for url, rel in list(self.assets.items()):
            if not rel.endswith(".js"):
                continue
            path = self.cfg.out_dir / rel
            if not path.exists() or path.stat().st_size > 4_000_000:
                continue
            try:
                text = path.read_text("utf-8", errors="ignore")
            except OSError:
                continue
            base = f"{urlsplit(page_url).scheme}://{urlsplit(page_url).netloc}"
            for match in ROUTE_RE.finditer(text):
                route = match.group(1)
                if route in self._seen_route_stubs:
                    continue
                self._seen_route_stubs.add(route)
                self.enqueue(base + route, depth + 1, source="js-route:" + url)

    def page(self, url: str) -> str | None:
        """Linker hook: local path for an internal page, queueing it for crawling."""
        norm = U.normalize(url)
        if not norm or not self.is_internal(norm):
            return None
        if U.info(norm).is_asset:
            return None
        if U.should_skip_page(norm, self.cfg.exclude_patterns):
            return None
        self.enqueue(norm, getattr(self, "_current_depth", 0), source="link")
        return "pages/" + U.page_relpath(norm)

    # ------------------------------------------------------------------ main loop
    def run(self) -> None:
        cfg = self.cfg
        cfg.ensure_dirs()
        for sub in (cfg.pages_dir, cfg.assets_dir, cfg.state_dir):
            sub.mkdir(parents=True, exist_ok=True)
        self.log(f"\n  engine: {self.engine.name}")
        self.load_state()
        self.init_robots()

        for start in cfg.start_urls:
            self.enqueue(start, 0, source="start")
        for seed in cfg.seeds:
            self.enqueue(seed, 0, source="seed")

        processed = 0
        try:
            while self.queue:
                if len(self.pages) >= cfg.max_pages:
                    self.log(f"  reached --max-pages ({cfg.max_pages}); stopping")
                    break
                url, depth, source = self.queue.pop(0)
                key = U.canonical_key(url)
                self.queued.pop(key, None)
                if key in self.pages:
                    continue
                try:
                    record = self.process_page(url, depth, source)
                    processed += 1
                except KeyboardInterrupt:
                    raise
                except Exception as exc:  # noqa: BLE001 - one bad page must not stop the crawl
                    self.pages[key] = PageRecord(
                        url=url, relpath=self.page_relpath(url), kind="error",
                        error=f"{type(exc).__name__}: {exc}", depth=depth,
                    )
                    self.log(f"  ! error on {url}: {exc}")
                    if cfg.verbose:
                        self.log(traceback.format_exc())
                self.report_progress(processed)
                if cfg.delay:
                    time.sleep(cfg.delay)
                if processed % 10 == 0:
                    self.save_state()
        except KeyboardInterrupt:
            self.log("\n  interrupted - saving what we have")
        finally:
            self.save_state()
            self.engine.save_session()

    def report_progress(self, processed: int) -> None:
        last = list(self.pages.values())[-1] if self.pages else None
        if not last:
            return
        symbol = {"page": "ok", "blocked": "AUTH", "error": "ERR", "asset-only": "asset"}.get(last.kind, "?")
        self.log(
            f"  [{processed:4d}] {symbol:4s} q={len(self.queue):4d} assets={self.asset_count:4d} "
            f"{last.relpath[:64]}  <- {last.url[:80]}"
        )

    # ------------------------------------------------------------------ outputs
    def finish(self) -> dict:
        self.log("\n  building offline navigation (index, menus, sitemap)...")
        return report.build_outputs(self)
