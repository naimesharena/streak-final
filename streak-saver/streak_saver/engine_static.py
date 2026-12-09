"""The no-browser engine: plain HTTP + regex link extraction.

Use it for static sites, for the offline demo, or as a fallback when Playwright
cannot be installed. It cannot run JavaScript, so it only sees server-rendered HTML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import urls as U
from .http_client import Fetcher, Response, decode_body

LINK_ATTR_RE = re.compile(
    r"""<(?P<tag>a|area|link|iframe|frame)\b[^>]*?(?:href|src)\s*=\s*(?P<q>["'])(?P<url>.*?)(?P=q)""",
    re.I | re.S,
)
ANY_HREF_RE = re.compile(r"""\bhref\s*=\s*(?P<q>["'])(?P<url>.*?)(?P=q)""", re.I | re.S)
ONCLICK_LOCATION_RE = re.compile(
    r"""(?:location(?:\.href)?\s*=|window\.open\()\s*['"]([^'"]+)['"]""", re.I
)
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
ASSET_ATTR_RE = re.compile(
    r"""<(?:img|source|video|audio|embed|input|body|div|section|link|script|iframe)\b[^>]*?"""
    r"""(?:src|href|poster|data-src|data-bg|content)\s*=\s*(?P<q>["'])(?P<url>.*?)(?P=q)""",
    re.I | re.S,
)

LOGIN_HINTS = (
    'type="password"', "type='password'", "name=\"password\"", "name='password'",
    "sign in", "log in", "login",
)


@dataclass
class PageResult:
    url: str
    final_url: str
    status: int
    html: str
    title: str
    links: list[str]
    assets: list[str]
    headers: dict[str, str]

    @property
    def ok(self) -> bool:
        return self.status == 200 and bool(self.html)

    @property
    def looks_like_login(self) -> bool:
        low = self.html.lower()
        return any(hint in low for hint in LOGIN_HINTS) and "password" in low


class StaticEngine:
    name = "static"

    def __init__(self, cfg, fetcher: Fetcher | None = None):
        self.cfg = cfg
        self.fetcher = fetcher or Fetcher(cfg.user_agent, None, cfg.ignore_tls_errors)
        self.page_fetcher = self.fetcher

    # ------------------------------------------------------------------ session
    def load_session(self) -> bool:
        """Load cookies from a session.json written by the Playwright login."""
        path = self.cfg.session_file
        if path and path.exists():
            try:
                import json

                data = json.loads(path.read_text("utf-8"))
                cookies = data.get("cookies") if isinstance(data, dict) else None
                if cookies:
                    self.fetcher._add_cookies(cookies)
            except (OSError, ValueError):
                pass
        return bool(self.fetcher.cookie_dict())

    def set_cookies(self, cookies: list[dict]) -> None:
        self.fetcher._add_cookies(cookies)

    def close(self) -> None:
        return None

    # ------------------------------------------------------------------ fetching
    def fetch_page(self, url: str, referer: str | None = None) -> PageResult:
        resp = self.page_fetcher.get(url, referer=referer)
        if resp is None:
            return PageResult(url, url, 0, "", "", [], [], {})
        html = ""
        if resp.content_type in ("text/html", "application/xhtml+xml", "") or "html" in resp.content_type:
            html = decode_body(resp.body, resp.headers.get("content-type"))
        hrefs = []
        for match in ANY_HREF_RE.finditer(html):
            hrefs.append(match.group("url"))
        for match in ONCLICK_LOCATION_RE.finditer(html):
            hrefs.append(match.group(1))
        links = [u for u in (U.normalize(h, base=resp.url) for h in hrefs) if u]
        assets = []
        for match in ASSET_ATTR_RE.finditer(html):
            norm = U.normalize(match.group("url"), base=resp.url)
            if norm:
                assets.append(norm)
        for match in re.finditer(r"url\(\s*['\"]?([^'\")]+)", html, re.I):
            norm = U.normalize(match.group(1), base=resp.url)
            if norm:
                assets.append(norm)
        title_match = TITLE_RE.search(html)
        title = re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else ""
        return PageResult(url, resp.url, resp.status, html, title, links, assets, resp.headers)

    def get_asset(self, url: str, referer: str | None = None) -> Response | None:
        return self.fetcher.get(url, referer=referer)

    def after_load(self, result: PageResult) -> PageResult:
        """Nothing to post-process without a browser."""
        return result

    def cookies(self) -> list[dict]:
        return [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path}
                for c in self.fetcher.jar]

    def save_session(self) -> None:
        return None
