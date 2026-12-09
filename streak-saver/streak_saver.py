#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""StreakSaver - download streak.tech (including the login-protected dashboard and
every menu/submenu page) into a browsable offline copy.

One single file. Standard library only, except for one optional package:

    playwright   a real browser. Needed to log in and render the dashboard.

Quick start (Windows):

    python streak_saver.py login     # log in once in a browser -> session.json
    python streak_saver.py crawl --zip
    python streak_saver.py verify    # check every local link resolves

Or just run it with no arguments for a menu. The archive appears in streak-site/;
open streak-site/index.html, or use viewer.py to browse it offline.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html as htmllib
import json
import posixpath
import re
import shutil
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import zlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.cookiejar import Cookie, CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterable, Protocol
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

VERSION = "1.0.0"


# ===========================================================================
# CONFIGURATION
# ===========================================================================
DEFAULT_START_URLS = ["https://www.streak.tech/"]
DEFAULT_LOGIN_URL = "https://www.streak.tech/login"


@dataclass
class Config:
    start_urls: list[str] = field(default_factory=lambda: list(DEFAULT_START_URLS))
    login_url: str = DEFAULT_LOGIN_URL
    out_dir: Path = Path("streak-site")

    # crawling
    allowed_hosts: set[str] = field(default_factory=lambda: {"streak.tech", "*.streak.tech"})
    max_pages: int = 5000
    max_depth: int = 12
    max_bytes: int = 0              # 0 = unlimited
    delay: float = 0.35
    timeout_ms: int = 45000
    workers: int = 4
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 StreakSaver/1.0 (personal archive)"
    )

    include_patterns: list[str] = field(default_factory=list)
    exclude_patterns: list[str] = field(default_factory=list)
    seeds: list[str] = field(default_factory=list)          # extra URLs to crawl first
    download_external_assets: bool = True                   # css/js/fonts from CDNs
    discover_routes: bool = True                            # mine bundles for SPA routes

    # login / session
    interactive_login: bool = True
    session_file: Path = Path("session.json")
    logged_in_selector: str | None = None
    logged_in_text: list[str] = field(default_factory=lambda: ["log out", "logout", "sign out", "signout"])
    keep_browser_open: bool = False
    headless: bool = True

    # behaviour
    landing_url: str | None = None   # where the user ended up after logging in
    scroll_steps: int = 3
    expand_menus: bool = True
    click_menus: bool = True
    save_api: bool = False
    robots: bool = True
    resume: bool = True
    retries: int = 2
    banner: bool = True
    drop_scripts: bool = True       # strip <script> so saved SPAs render their content offline
    zip_output: bool = False
    ignore_tls_errors: bool = True
    verbose: bool = False
    engine: str = "auto"            # auto | playwright | static
    demo: bool = False

    def ensure_dirs(self) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)

    @property
    def pages_dir(self) -> Path:
        return self.out_dir / "pages"

    @property
    def assets_dir(self) -> Path:
        return self.out_dir / "assets"

    @property
    def state_dir(self) -> Path:
        return self.out_dir / ".streak-saver"

    @property
    def api_dir(self) -> Path:
        return self.out_dir / "_api"


# ===========================================================================
# URL NORMALISATION, FILTERING AND URL -> FILE MAPPING
# ===========================================================================
# File extensions that are never treated as crawlable pages.
ASSET_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp", ".tif", ".tiff",
    ".css", ".js", ".mjs", ".map", ".json", ".xml", ".txt", ".csv", ".pdf", ".doc", ".docx",
    ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".rar", ".7z", ".gz", ".tar", ".mp3", ".wav",
    ".ogg", ".mp4", ".webm", ".mov", ".avi", ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".wasm", ".webmanifest", ".rss", ".atom",
}

# Paths that are dangerous / pointless to crawl.
SKIP_PATTERNS = [
    r"/log-?out", r"/log-?off", r"/sign-?out", r"/signout", r"/disconnect",
    r"/delete", r"/destroy", r"/remove-all", r"/cancel-account", r"/deactivate",
    r"/unsubscribe", r"/revoke", r"/oauth", r"/callback", r"/sso/", r"/auth/redirect",
    r"/api/", r"/_next/", r"/_nuxt/", r"/cdn-cgi/",
    r"[?&](?:delete|destroy|logout|signout)=",
]
SKIP_RE = re.compile("|".join(SKIP_PATTERNS), re.I)

UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def sanitize_segment(segment: str, maxlen: int = 60) -> str:
    """Turn one URL path segment into a safe file-name segment (Windows safe)."""
    segment = unquote(segment)
    segment = UNSAFE_CHARS.sub("_", segment)
    segment = segment.strip("._") or "_"
    if segment.split(".")[0].lower() in WINDOWS_RESERVED:
        segment = "_" + segment
    if len(segment) > maxlen:
        digest = hashlib.sha1(segment.encode("utf-8")).hexdigest()[:8]
        stem, dot, ext = segment.rpartition(".")
        if dot and len(ext) <= 8 and stem:
            keep = maxlen - len(ext) - len(digest) - 2
            segment = f"{stem[:keep]}_{digest}.{ext}"
        else:
            segment = f"{segment[:maxlen - len(digest) - 1]}_{digest}"
    # A trailing dot/space is invalid on Windows.
    return segment.rstrip(". ")


def short_hash(text: str, length: int = 6) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:length]


@dataclass(frozen=True)
class UrlInfo:
    url: str          # full url including hash route (page identity)
    fetch_url: str    # what to actually load (hash removed for http requests)
    host: str
    path: str
    query: str
    fragment: str
    scheme: str

    @property
    def is_asset(self) -> bool:
        ext = splitext(self.path)
        return ext in ASSET_EXTENSIONS

    @property
    def looks_like_page(self) -> bool:
        return not self.is_asset


def splitext(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[-1].lower()


def normalize(raw: str, base: str | None = None) -> str | None:
    """Resolve + normalise a URL. Returns None when it is not a usable http(s) URL."""
    if not raw:
        return None
    raw = raw.strip()
    if not raw or raw.startswith(("#", "javascript:", "mailto:", "tel:", "data:", "blob:", "sms:", "whatsapp:")):
        return None
    try:
        url = urljoin(base or "", raw)
    except ValueError:
        return None
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return None
    if not parts.hostname:
        return None
    host = parts.hostname.lower()
    if host.startswith("www."):
        host = host[4:]
    scheme = "https" if parts.scheme == "https" else "http"
    netloc = host
    if parts.port and not ((scheme == "https" and parts.port == 443) or (scheme == "http" and parts.port == 80)):
        netloc = f"{host}:{parts.port}"
    path = parts.path or "/"
    # collapse // and /./ and /../
    segments: list[str] = []
    for seg in path.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if segments:
                segments.pop()
            continue
        segments.append(seg)
    path = "/" + "/".join(segments)
    if parts.path.endswith("/") and path != "/":
        path += "/"
    query_pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                   if not k.lower().startswith("utm_")]
    query = urlencode(sorted(query_pairs)) if query_pairs else ""
    fragment = parts.fragment or ""
    clean = urlunsplit((scheme, netloc, path, query, fragment))
    return clean


def url_info(url: str) -> UrlInfo:
    parts = urlsplit(url)
    fetch_url = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    return UrlInfo(
        url=url,
        fetch_url=fetch_url,
        host=(parts.hostname or "").lower(),
        path=parts.path or "/",
        query=parts.query,
        fragment=parts.fragment or "",
        scheme=parts.scheme,
    )


def host_allowed(host: str, allowed_hosts: set[str]) -> bool:
    host = (host or "").lower()
    host = host[4:] if host.startswith("www.") else host
    for allowed in allowed_hosts:
        allowed = allowed.lower()
        if allowed.startswith("*."):
            apex = allowed[2:]
            if host == apex or host.endswith("." + apex):
                return True
        elif host == allowed:
            return True
    return False


def should_skip_page(url: str, extra_patterns: list[str] | None = None) -> bool:
    if SKIP_RE.search(url):
        return True
    for pattern in extra_patterns or []:
        if re.search(pattern, url, re.I):
            return True
    return False


def query_slug(query: str, maxlen: int = 28) -> str:
    if not query:
        return ""
    slug = UNSAFE_CHARS.sub("-", unquote(query)).strip("-")
    slug = slug[:maxlen].strip("-")
    return f"{slug}-{short_hash(query)}" if slug else short_hash(query)


def page_relpath(url: str) -> str:
    """Map a page URL to a local path such as ``dashboard/reports/index.html``."""
    u = url_info(url)
    parts: list[str] = []
    path_segments = [s for s in u.path.split("/") if s]
    for segment in path_segments:
        parts.append(sanitize_segment(segment))
    trailing_slash = u.path.endswith("/")
    if not parts:
        parts = ["index.html"]
    elif trailing_slash:
        parts.append("index.html")
    else:
        filename = parts[-1]
        ext = splitext(filename)
        if ext in (".html", ".htm", ".xhtml"):
            pass
        elif ext and ext not in ASSET_EXTENSIONS:
            parts[-1] = filename + ".html"
        elif ext and ext in ASSET_EXTENSIONS:
            parts[-1] = filename + ".html"
        else:
            parts.append("index.html")
    if u.query:
        last = parts[-1]
        stem, dot, ext = last.rpartition(".")
        if dot:
            parts[-1] = f"{stem}__{query_slug(u.query)}.{ext}"
        else:
            parts[-1] = f"{last}__{query_slug(u.query)}"
    if u.fragment:
        last = parts[-1]
        stem, dot, ext = last.rpartition(".")
        frag = sanitize_segment(u.fragment, 24)
        if dot:
            parts[-1] = f"{stem}__h-{frag}.{ext}"
        else:
            parts[-1] = f"{last}__h-{frag}"
    # Keep the total path comfortably below the Windows 260-char limit.
    relpath = "/".join(parts)
    if len(relpath) > 150:
        digest = short_hash(url, 10)
        head = "/".join(parts[:-1])
        base = parts[-1]
        keep = max(20, 150 - len(head) - len(digest) - 8)
        parts[-1] = f"{base[:keep].rstrip('._')}__{digest}.html"
        relpath = "/".join(p for p in parts if p)
    return relpath


def asset_relpath(url: str, prefix: str = "assets") -> str:
    """Map an asset URL to ``assets/<host>/<path>``."""
    u = url_info(url)
    parts = [sanitize_segment(s) for s in u.path.split("/") if s]
    if not parts:
        parts = ["index"]
    if u.query:
        last = parts[-1]
        stem, dot, ext = last.rpartition(".")
        if dot:
            parts[-1] = f"{stem}-{query_slug(u.query, 16)}.{ext}"
        else:
            parts[-1] = f"{last}-{short_hash(u.query)}"
    if not splitext(parts[-1]):
        # Give extension-less asset endpoints a sane extension via callers; keep as-is here.
        parts[-1] = parts[-1] + ".bin"
    relpath = "/".join([prefix, sanitize_segment(u.host or "site", 40), *parts])
    if len(relpath) > 180:
        head, _, last = relpath.rpartition("/")
        digest = short_hash(url, 10)
        stem, dot, ext = last.rpartition(".")
        keep = max(24, 180 - len(head) - len(digest) - 10)
        last = f"{stem[:keep]}_{digest}.{ext}" if dot else f"{last[:keep]}_{digest}"
        relpath = f"{head}/{last}"
    return relpath


def relative_href(from_relpath: str, to_relpath: str) -> str:
    """Relative link from one output file to another (both posix-relative)."""
    import posixpath

    from_dir = posixpath.dirname(from_relpath)
    rel = posixpath.relpath(to_relpath, from_dir or ".")
    if rel.startswith(".."):
        return rel  # still fine for file:// relative links
    return rel


def same_origin(url: str, other: str) -> bool:
    a, b = urlsplit(url), urlsplit(other)
    norm = lambda h: (h or "").lower().removeprefix("www.")
    return a.scheme in ("http", "https") and norm(a.hostname) == norm(b.hostname)


def canonical_key(url: str) -> str:
    """Key used for de-duplication. Keeps the hash route, drops default ports."""
    u = url_info(url)
    host = u.host.removeprefix("www.")
    path = u.path.rstrip("/") or "/"
    key = f"{host}{path}"
    if u.query:
        key += "?" + u.query
    if u.fragment:
        key += "#" + u.fragment
    return key.lower()


# ===========================================================================
# HTTP CLIENT (stdlib, cookie aware)
# ===========================================================================
@dataclass
class Response:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def content_type(self) -> str:
        return (self.headers.get("content-type") or "").split(";")[0].strip().lower()

    @property
    def text(self) -> str:
        return decode_body(self.body, self.headers.get("content-type"), self.body and self.headers.get("_charset") or None)


def decode_body(body: bytes, content_type: str | None = None, override: str | None = None) -> str:
    charset = override
    if not charset and content_type and "charset=" in content_type.lower():
        charset = content_type.lower().split("charset=", 1)[1].split(";")[0].strip().strip('"')
    for candidate in filter(None, [charset, "utf-8", "cp1252", "latin-1"]):
        try:
            return body.decode(candidate, errors="replace")
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


class Fetcher:
    """Cookie-aware HTTP(S) getter that never raises on HTTP errors."""

    def __init__(self, user_agent: str, cookies: Iterable[dict] | None = None,
                 ignore_tls: bool = True, timeout: float = 45.0):
        self.user_agent = user_agent
        self.timeout = timeout
        self.jar = CookieJar()
        self._add_cookies(cookies or [])
        context = ssl.create_default_context()
        if ignore_tls:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        handlers = [
            urllib.request.HTTPCookieProcessor(self.jar),
            urllib.request.HTTPSHandler(context=context),
            urllib.request.HTTPRedirectHandler(),
        ]
        self.opener = urllib.request.build_opener(*handlers)

    def _add_cookies(self, cookies: Iterable[dict]) -> None:
        for cookie in cookies:
            try:
                domain = cookie.get("domain") or ""
                if not domain:
                    continue
                c = Cookie(
                    version=0,
                    name=cookie["name"],
                    value=cookie.get("value", ""),
                    port=None,
                    port_specified=False,
                    domain=domain,
                    domain_specified=domain.startswith("."),
                    domain_initial_dot=domain.startswith("."),
                    path=cookie.get("path") or "/",
                    path_specified=True,
                    secure=bool(cookie.get("secure")),
                    expires=int(cookie["expires"]) if cookie.get("expires") not in (None, -1) else None,
                    discard=cookie.get("expires") in (None, -1),
                    comment=None,
                    comment_url=None,
                    rest={"HttpOnly": cookie.get("httpOnly", False)},
                    rfc2109=False,
                )
                self.jar.set_cookie(c)
            except (KeyError, ValueError):
                continue

    def cookie_header(self, url: str) -> str:
        """Build a Cookie header for a URL, including cookies saved by the browser."""
        request = urllib.request.Request(url)
        self.jar.add_cookie_header(request)
        return request.get_header("Cookie") or ""

    def cookie_dict(self) -> dict[str, str]:
        return {c.name: c.value for c in self.jar}

    def get(self, url: str, referer: str | None = None, extra_headers: dict[str, str] | None = None,
            max_bytes: int = 0) -> Response | None:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
        }
        if referer:
            headers["Referer"] = referer
        headers.update(extra_headers or {})
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with self.opener.open(request, timeout=self.timeout) as resp:
                body = resp.read(max_bytes) if max_bytes else resp.read()
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                body = _decode_encoding(body, hdrs.get("content-encoding", ""))
                return Response(resp.geturl(), resp.status, hdrs, body)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:  # pragma: no cover - stream already closed
                body = b""
            hdrs = {k.lower(): v for k, v in (exc.headers or {}).items()}
            return Response(url, exc.code, hdrs, body)
        except (urllib.error.URLError, ssl.SSLError, ValueError, OSError):
            return None


def _decode_encoding(body: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    if not body:
        return body
    try:
        if "gzip" in encoding:
            return gzip.decompress(body)
        if "deflate" in encoding:
            try:
                return zlib.decompress(body)
            except zlib.error:
                return zlib.decompress(body, -zlib.MAX_WBITS)
    except (OSError, zlib.error):
        return body
    return body


# ===========================================================================
# HTML PARSING AND OFFLINE REWRITING
# ===========================================================================
VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr", "basefont", "frame", "isindex",
}
RAW_TEXT = {"script", "style", "textarea", "title", "xmp", "noscript"}
BLOCK_CLOSERS_P = {
    "address", "article", "aside", "blockquote", "center", "details", "dialog", "dir",
    "div", "dl", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hgroup", "hr", "main", "menu", "nav", "ol", "p", "pre",
    "section", "table", "ul", "li", "summary",
}
IMPLICIT_CLOSE: dict[str, set[str]] = {
    "li": {"li"},
    "dt": {"dt", "dd"},
    "dd": {"dt", "dd"},
    "tr": {"tr", "td", "th"},
    "td": {"td", "th"},
    "th": {"td", "th"},
    "option": {"option", "optgroup"},
    "optgroup": {"optgroup"},
    "p": BLOCK_CLOSERS_P,
    "thead": {"tbody", "tfoot"},
    "tbody": {"tbody", "tfoot"},
    "tfoot": {"tbody"},
}
URL_ATTRS = {
    "href": "link",
    "src": "asset",
    "poster": "asset",
    "action": "form",
    "data-src": "asset",
    "data-original": "asset",
    "data-bg": "asset",
    "xlink:href": "link",
}
SRCSET_ATTRS = {"srcset", "data-srcset", "imagesrcset"}
DROP_ATTRS = {"integrity", "nonce", "crossorigin"}


class Node:
    __slots__ = ("kind", "tag", "attrs", "children", "parent", "data")

    def __init__(self, kind: str, tag: str = "", attrs=None, data: str = ""):
        self.kind = kind                     # tag | text | comment | doctype | decl
        self.tag = tag
        self.attrs: list[list[str]] = attrs or []
        self.children: list[Node] = []
        self.parent: Node | None = None
        self.data = data

    def get(self, name: str) -> str | None:
        for k, v in self.attrs:
            if k == name:
                return v
        return None

    def set(self, name: str, value: str) -> None:
        for pair in self.attrs:
            if pair[0] == name:
                pair[1] = value
                return
        self.attrs.append([name, value])

    def delete(self, name: str) -> None:
        self.attrs = [p for p in self.attrs if p[0] != name]

    def classes(self) -> set[str]:
        return set((self.get("class") or "").split())

    def walk(self) -> Iterable["Node"]:
        yield self
        for child in self.children:
            yield from child.walk()

    def append(self, node: "Node") -> None:
        node.parent = self
        self.children.append(node)

    def text_content(self) -> str:
        if self.kind == "text":
            return self.data
        return "".join(c.text_content() for c in self.children)


class TreeBuilder:
    """Forgiving HTML -> tree."""

    TOKEN_RE = re.compile(
        r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<![^>]*>|<(/?)([a-zA-Z][a-zA-Z0-9:_-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>",
        re.S,
    )
    ATTR_RE = re.compile(
        r"([^\s=/>\"']+)(?:\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+))?", re.S
    )

    def parse(self, source: str) -> Node:
        self.root = Node("tag", "#document")
        self.stack: list[Node] = [self.root]
        self.src = source
        pos = 0
        low = source.lower()
        for match in self.TOKEN_RE.finditer(source):
            if match.start() > pos:
                self._text(source[pos:match.start()])
            token = match.group(0)
            pos = match.end()
            if token.startswith("<!--"):
                node = Node("comment", data=token[4:-3])
                self.stack[-1].append(node)
            elif token.startswith("<![CDATA["):
                self._text(token[9:-3])
            elif token.startswith("<!"):
                body = token[2:-1].strip()
                self.stack[-1].append(Node("doctype" if body.lower().startswith("doctype") else "decl", data=body))
            else:
                closing = match.group(1) == "/"
                tag = match.group(2).lower()
                attrs = self._attrs(match.group(3) or "")
                if closing:
                    self._close(tag)
                    continue
                self._open(tag, attrs, source, match.end(), low)
                # raw text elements: jump past their content
                if tag in RAW_TEXT and not token.endswith("/>"):
                    end_re = re.compile(rf"</\s*{tag}\s*>", re.I)
                    end = end_re.search(source, pos)
                    body = source[pos:end.start()] if end else source[pos:]
                    if body:
                        node = Node("text", data=body)
                        self.stack[-1].append(node)
                    pos = end.end() if end else len(source)
        return self.root

    def _attrs(self, raw: str) -> list[list[str]]:
        attrs: list[list[str]] = []
        for m in self.ATTR_RE.finditer(raw):
            name = m.group(1).lower()
            if name in ("/", ""):
                continue
            value = m.group(2) or ""
            if value[:1] in ("'", '"'):
                value = value[1:-1]
            attrs.append([name, htmllib.unescape(value)])
        return attrs

    def _close(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return
        # stray end tag: ignore

    def _open(self, tag: str, attrs, source: str, pos: int, low: str) -> None:
        closers = IMPLICIT_CLOSE.get(tag)
        if closers:
            top = self.stack[-1]
            if top.tag in closers:
                self.stack.pop()
        if tag == "body" and any(n.tag == "head" for n in self.stack):
            while self.stack[-1].tag != "html" and len(self.stack) > 1:
                self.stack.pop()
        node = Node("tag", tag, attrs)
        self.stack[-1].append(node)
        if tag not in VOID:
            self.stack.append(node)

    def _text(self, text: str) -> None:
        if not text:
            return
        self.stack[-1].append(Node("text", data=htmllib.unescape(text)))


def _escape_text(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_attr(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "&#10;")
    )


def serialize(node: Node) -> str:
    out: list[str] = []
    _serialize(node, out)
    return "".join(out)


def _serialize(node: Node, out: list[str]) -> None:
    if node.kind == "text":
        if node.parent is not None and node.parent.tag in ("script", "style"):
            out.append(node.data)
        else:
            out.append(_escape_text(node.data))
        return
    if node.kind == "comment":
        out.append(f"<!--{node.data}-->")
        return
    if node.kind in ("doctype", "decl", "cdata"):
        out.append(f"<!{node.data}>")
        return
    tag = node.tag
    if tag == "#document":
        for child in node.children:
            _serialize(child, out)
        return
    out.append("<" + tag)
    for name, value in node.attrs:
        if value == "":
            out.append(f' {name}=""')
        else:
            out.append(f' {name}="{_escape_attr(value)}"')
    out.append(">")
    if tag in VOID:
        return
    for child in node.children:
        _serialize(child, out)
    out.append(f"</{tag}>")


class Linker(Protocol):
    """What the rewriter is allowed to ask the crawler."""

    def asset(self, url: str, kind: str = "asset") -> str | None:
        """Register an asset for download; return its path relative to out_dir."""

    def page(self, url: str) -> str | None:
        """Return the local relpath that will hold this page (queued if needed)."""

    def is_internal(self, url: str) -> bool: ...


CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)([^'\")]+?)\1\s*\)", re.I)
CSS_IMPORT_RE = re.compile(r"@import\s+(['\"])([^'\"]+)\1", re.I)


@dataclass
class RewriteStats:
    links: int = 0
    assets: int = 0
    forms: int = 0
    dropped_scripts: int = 0
    external_left: int = 0
    failed: int = 0


def rewrite_css(css: str, css_url: str, linker: Linker, from_dir: str) -> tuple[str, RewriteStats]:
    """Rewrite ``url(...)`` / ``@import`` references inside a stylesheet."""
    stats = RewriteStats()

    def repl_url(match: re.Match) -> str:
        raw = match.group(2).strip()
        if raw.startswith(("data:", "#")):
            return match.group(0)
        target = normalize(raw, base=css_url)
        if not target:
            return match.group(0)
        local = linker.asset(target, "asset")
        stats.assets += 1
        if not local:
            stats.failed += 1
            return match.group(0)
        return f"url('{_rel(from_dir, local)}')"

    def repl_import(match: re.Match) -> str:
        raw = match.group(2).strip()
        target = normalize(raw, base=css_url)
        if not target:
            return match.group(0)
        local = linker.asset(target, "css")
        stats.assets += 1
        if not local:
            stats.failed += 1
            return match.group(0)
        return f'@import url("{_rel(from_dir, local)}")'

    css = CSS_IMPORT_RE.sub(repl_import, css)
    css = CSS_URL_RE.sub(repl_url, css)
    return css, stats


def _rel(from_relpath: str, to_relpath: str) -> str:
    """Relative URL from the directory of ``from_relpath`` to ``to_relpath``."""
    from_dir = posixpath.dirname(from_relpath) or "."
    rel = posixpath.relpath(to_relpath, from_dir)
    return rel.replace("\\", "/")


def rewrite_document(
    html_text: str,
    page_url: str,
    page_relpath: str,
    linker: Linker,
    *,
    drop_scripts: bool = False,
    keep_only_inline_scripts: bool = False,
    forms_to: str = "_forms.html",
    rewrite_srcset: bool = True,
) -> tuple[str, RewriteStats, list[str]]:
    """Rewrite one HTML document for offline use.

    Returns the new HTML, stats about what was rewritten, and every internal page
    URL discovered on the page (used for crawling).
    """
    stats = RewriteStats()
    discovered: list[str] = []
    page_dir = posixpath.dirname(page_relpath) or "."

    tree = TreeBuilder().parse(html_text)

    # --- <base href> would break relative links; fold it into the page URL.
    for node in list(tree.walk()):
        if node.tag == "base":
            href = node.get("href")
            if href:
                page_url = normalize(href, base=page_url) or page_url
            node.parent and node.parent.children.remove(node)

    def resolve_attr(node: Node, attr: str, mode: str) -> None:
        raw = node.get(attr)
        if raw is None or raw.strip() == "":
            return
        if raw.strip().startswith(("#", "javascript:", "mailto:", "tel:", "data:", "blob:", "sms:")):
            return
        target = normalize(raw, base=page_url)
        if not target:
            return
        internal = linker.is_internal(target)
        if mode == "form":
            if internal:
                node.set("action", _rel(page_relpath, forms_to) if forms_to else "")
                node.delete("method")
                stats.forms += 1
            return
        if mode == "asset":
            local = linker.asset(target, "asset")
            stats.assets += 1
            if local:
                node.set(attr, _rel(page_relpath, local))
            else:
                # keep an absolute URL so the page still works if opened online
                node.set(attr, target)
            return
        # mode == "link"
        if internal:
            target_info = url_info(target)
            if target_info.is_asset:
                # downloads, exports, attachments: store the file itself
                local = linker.asset(target, "asset")
                if local:
                    node.set(attr, _rel(page_relpath, local))
                    stats.links += 1
                else:
                    node.set(attr, target)
                return
            if node.tag in ("a", "area", "iframe", "frame"):
                discovered.append(target)
            local_page = linker.page(target)
            if local_page:
                node.set(attr, _rel(page_relpath, local_page))
                stats.links += 1
            return
        # external
        if node.tag in ("a", "area"):
            stats.external_left += 1
            node.set("rel", "noopener nofollow")
            node.set("target", "_blank")
        else:
            node.set(attr, target)

    def handle_srcset(node: Node, attr: str) -> None:
        raw = node.get(attr)
        if not raw:
            return
        parts = []
        for candidate in raw.split(","):
            bits = candidate.strip().split()
            if not bits:
                continue
            url = bits[0]
            descriptor = " ".join(bits[1:])
            target = normalize(url, base=page_url)
            local = linker.asset(target, "asset") if target else None
            if local:
                parts.append((_rel(page_relpath, local) + (" " + descriptor if descriptor else "")).strip())
            else:
                parts.append(candidate.strip())
        if parts:
            node.set(attr, ", ".join(parts))

    # materialise the walk: removing nodes during iteration would skip siblings
    for node in list(tree.walk()):
        if node.kind != "tag":
            continue
        if node.tag == "script":
            src = node.get("src")
            if drop_scripts:
                # keep the bundle in assets/ (handy later) but do not run it offline
                if src:
                    resolve_attr(node, "src", "asset")
                if node.parent is not None and node in node.parent.children:
                    node.parent.children.remove(node)
                stats.dropped_scripts += 1
                continue
            if keep_only_inline_scripts and src:
                continue
            for attr in ("src",):
                resolve_attr(node, attr, "asset")
            node.delete("integrity")
            node.delete("crossorigin")
            continue
        for attr, mode in URL_ATTRS.items():
            if node.get(attr) is None:
                continue
            if node.tag in ("iframe", "frame") and attr == "src":
                mode = "link"          # an embedded document is a page, not an asset
            resolve_attr(node, attr, mode)
        if rewrite_srcset:
            for attr in SRCSET_ATTRS:
                if node.get(attr) is not None:
                    handle_srcset(node, attr)
        if node.get("style"):
            css, _ = rewrite_css(node.get("style"), page_url, linker, page_relpath)
            node.set("style", css)
        if node.tag == "style":
            for child in node.children:
                if child.kind == "text":
                    child.data, s = rewrite_css(child.data, page_url, linker, page_relpath)
                    stats.assets += s.assets
                    stats.failed += s.failed
        if node.tag == "meta":
            if (node.get("http-equiv") or "").lower() == "refresh":
                content = node.get("content") or ""
                m = re.search(r"url\s*=\s*['\"]?([^'\";]+)", content, re.I)
                if m:
                    target = normalize(m.group(1), base=page_url)
                    local = linker.page(target) if target and linker.is_internal(target) else None
                    if local:
                        prefix = content[:m.start(1)]
                        node.set("content", prefix + _rel(page_relpath, local))
        for attr in DROP_ATTRS:
            if node.get(attr) and node.tag not in ("link",):
                node.delete(attr)

    body = serialize(tree)
    body = _ensure_charset(body)
    body = _ensure_title(body, page_url)
    return body, stats, discovered


def _ensure_charset(doc: str) -> str:
    if re.search(r"<meta[^>]+charset", doc, re.I):
        return doc
    meta = '<meta charset="utf-8">'
    if re.search(r"<head[^>]*>", doc, re.I):
        return re.sub(r"(<head[^>]*>)", r"\1" + meta, doc, count=1, flags=re.I)
    if re.search(r"<html[^>]*>", doc, re.I):
        return re.sub(r"(<html[^>]*>)", r"\1<head>" + meta + "</head>", doc, count=1, flags=re.I)
    return meta + doc


def _ensure_title(doc: str, page_url: str) -> str:
    if re.search(r"<title[^>]*>", doc, re.I):
        return doc
    page_info = url_info(page_url)
    label = htmllib.escape(page_info.path + (("#" + page_info.fragment) if page_info.fragment else ""))
    title = f"<title>{label or 'Streak archive'}</title>"
    charset = re.search(r'<meta[^>]+charset[^>]*>', doc, re.I)
    if charset:
        return doc[:charset.end()] + title + doc[charset.end():]
    if re.search(r"<head[^>]*>", doc, re.I):
        return re.sub(r"(<head[^>]*>)", r"\1" + title, doc, count=1, flags=re.I)
    return title + doc


# ---------------------------------------------------------------- link helpers

JS_SKIP = re.compile(
    r"^(?:javascript:|mailto:|tel:|data:|blob:|#|about:|chrome:|edge:|javascript\.)", re.I
)


def clean_page_url(url: str) -> str | None:
    """Normalise a link that a browser handed us into a crawlable URL."""
    if not url or JS_SKIP.match(url.strip()):
        return None
    norm = normalize(url)
    if not norm:
        return None
    if urlsplit(norm).path in ("", "/") and urlsplit(norm).query == "":
        pass
    return norm


def guess_asset_extension(url: str, content_type: str) -> str:
    """Pick a file extension for a downloaded asset when the URL has none."""
    ext = splitext(url_info(url).path)
    if ext:
        return ext
    ct = (content_type or "").split(";")[0].strip().lower()
    return {
        "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
        "image/svg+xml": ".svg", "image/webp": ".webp", "image/avif": ".avif",
        "image/x-icon": ".ico", "image/vnd.microsoft.icon": ".ico",
        "font/woff": ".woff", "font/woff2": ".woff2", "font/ttf": ".ttf",
        "font/otf": ".otf", "application/font-woff": ".woff",
        "text/css": ".css", "application/javascript": ".js", "text/javascript": ".js",
        "application/json": ".json", "text/html": ".html",
    }.get(ct, ".bin")

# Small wrappers that keep this flattened module easy to use from scripts.
def parse_html(source: str) -> Node:
    return TreeBuilder().parse(source)


def walk_tree(node: Node):
    return node.walk()



# ===========================================================================
# ENGINE SELECTION
# ===========================================================================
def playwright_available() -> bool:
    # True when the optional browser automation package is importable.
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def make_engine(cfg: Config, log=print):
    # Pick a crawl engine: the browser when available, else plain HTTP.
    choice = (cfg.engine or "auto").lower()
    if choice == "static":
        return StaticEngine(cfg)
    if choice == "playwright":
        engine = PlaywrightEngine(cfg, log=log)
        engine.start()
        return engine
    if playwright_available():
        engine = PlaywrightEngine(cfg, log=log)
        engine.start()
        return engine
    log("  note: Playwright is not installed, so JavaScript pages render partially.")
    log("        For the full logged-in dashboard install it with:")
    log("          pip install playwright")
    log("          python -m playwright install chromium")
    return StaticEngine(cfg)




# ===========================================================================
# CRAWL ENGINE - no browser
# ===========================================================================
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
        links = [u for u in (normalize(h, base=resp.url) for h in hrefs) if u]
        assets = []
        for match in ASSET_ATTR_RE.finditer(html):
            norm = normalize(match.group("url"), base=resp.url)
            if norm:
                assets.append(norm)
        for match in re.finditer(r"url\(\s*['\"]?([^'\")]+)", html, re.I):
            norm = normalize(match.group(1), base=resp.url)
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


# ===========================================================================
# CRAWL ENGINE - real browser (login, menus, capture)
# ===========================================================================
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
                rel = asset_relpath(url, prefix="_api")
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


# ===========================================================================
# OFFLINE NAVIGATION (index / menus / sitemap / search)
# ===========================================================================
BANNER_CSS = """
#streak-archive-banner{position:fixed;left:0;right:0;bottom:0;z-index:2147483647;display:flex;gap:12px;
align-items:center;justify-content:center;flex-wrap:wrap;background:#111827;color:#f9fafb;
font:500 13px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;padding:9px 14px;
box-shadow:0 -2px 12px rgba(0,0,0,.35);opacity:.97}
#streak-archive-banner a{color:#93c5fd;text-decoration:none;border-bottom:1px dotted #93c5fd}
#streak-archive-banner button{background:#374151;color:#f9fafb;border:0;border-radius:5px;
padding:4px 9px;font:inherit;cursor:pointer}
#streak-archive-banner .tag{background:#2563eb;border-radius:4px;padding:1px 6px;font-size:11px;
letter-spacing:.04em;text-transform:uppercase}
"""

BANNER_SCRIPT = """
(function(){try{
 var b=document.getElementById('streak-archive-banner');if(!b)return;
 var k='streak-archive-banner-hidden';
 if(sessionStorage.getItem(k)==='1'){b.style.display='none';}
 b.querySelector('button').addEventListener('click',function(){
   b.style.display='none';try{sessionStorage.setItem(k,'1')}catch(e){}
 });
}catch(e){}})();
"""


def _href_rel(from_relpath: str, to_relpath: str) -> str:
    return posixpath.relpath(to_relpath, posixpath.dirname(from_relpath) or ".").replace("\\", "/")


def inject_banner(doc: str, *, title: str, original_url: str, relpath: str,
                  internal_note: str = "") -> str:
    """Add a fixed notice bar with links back to the archive navigation."""
    label = htmllib.escape(title or "page")
    link_kb = htmllib.escape(_href_rel(relpath, "menus.html"))
    link_map = htmllib.escape(_href_rel(relpath, "sitemap.html"))
    link_home = htmllib.escape(_href_rel(relpath, "index.html"))
    banner = (
        f'<style id="streak-archive-banner-style">{BANNER_CSS}</style>'
        f'<div id="streak-archive-banner" role="note">'
        f'<span class="tag">offline archive</span>'
        f'<span>{label}</span>'
        f'<a href="{link_home}">Home</a>'
        f'<a href="{link_kb}">Menus</a>'
        f'<a href="{link_map}">All pages</a>'
        f'<a href="{htmllib.escape(original_url, quote=True)}" target="_blank" rel="noopener">Live original</a>'
        f'<button type="button" aria-label="hide">&times;</button>'
        f"</div>"
        f"<script>{BANNER_SCRIPT}</script>"
    )
    if re.search(r"</body\s*>", doc, re.I):
        return re.sub(r"</body\s*>", lambda _: banner + "</body>", doc, count=1, flags=re.I)
    return doc + banner


STYLE = """
:root{--bg:#0b1020;--panel:#141b31;--panel2:#1b2440;--fg:#e8ecf8;--muted:#93a0c0;--accent:#5b8cff;
--line:#27304d;--ok:#34d399;--warn:#fbbf24;--err:#f87171}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 -apple-system,BlinkMacSystemFont,
"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
header{padding:26px 28px 18px;border-bottom:1px solid var(--line);background:
linear-gradient(180deg,#111a33,#0b1020)}
h1{margin:0 0 6px;font-size:23px;letter-spacing:-.01em}
h2{margin:26px 0 10px;font-size:16px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted)}
main{padding:8px 28px 60px;max-width:1180px}
a{color:var(--accent)}
.sub{color:var(--muted);font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.card h3{margin:0 0 4px;font-size:14px}
.card .url{font-size:11px;color:var(--muted);word-break:break-all}
.stats{display:flex;gap:22px;flex-wrap:wrap;margin-top:14px}
.stat b{display:block;font-size:20px}
.stat span{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted)}
input[type=search]{width:100%;max-width:460px;padding:10px 13px;border-radius:8px;border:1px solid var(--line);
background:var(--panel);color:var(--fg);font:inherit}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 9px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:11px;letter-spacing:.06em;text-transform:uppercase}
tr:hover td{background:#17203a}
.pill{display:inline-block;padding:1px 7px;border-radius:20px;font-size:11px;background:#243055;color:#c7d2fe}
.pill.warn{background:#4a3410;color:var(--warn)}
.pill.err{background:#4a1a1a;color:var(--err)}
.pill.ok{background:#0f3a2b;color:var(--ok)}
code{background:#0f1730;padding:1px 5px;border-radius:4px;font-size:12px}
details summary{cursor:pointer;color:var(--muted)}
.warnbox{background:#3a2a0d;border:1px solid #6b4e14;color:#fde68a;padding:12px 14px;border-radius:9px;
margin:16px 0;font-size:13px}
"""

SEARCH_SCRIPT = """
(function(){
  var input=document.getElementById('q');if(!input)return;
  var rows=[].slice.call(document.querySelectorAll('[data-page]'));
  var empty=document.getElementById('empty');
  function run(){
    var q=input.value.trim().toLowerCase();
    var shown=0;
    rows.forEach(function(row){
      var hit=!q||row.getAttribute('data-search').indexOf(q)>-1;
      row.style.display=hit?'':'none';if(hit)shown++;
    });
    if(empty)empty.style.display=shown?'none':'';
    var c=document.getElementById('count');if(c)c.textContent=shown+' shown';
  }
  input.addEventListener('input',run);run();
})();
"""


def _page_label(rec) -> str:
    if rec.title:
        return rec.title
    return (rec.relpath.rsplit("/", 1)[-1] or "index").replace(".html", "") or "index"


def _group_key(rec) -> str:
    parts = rec.relpath.split("/")
    if len(parts) > 1:
        return parts[0]
    return "(root)"


def _top_pages(records) -> list[tuple[str, list]]:
    groups: dict[str, list] = defaultdict(list)
    for rec in records:
        groups[_group_key(rec)].append(rec)
    ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return [(name, sorted(items, key=lambda r: (r.depth, r.relpath))) for name, items in ordered]


def _record_json(rec) -> str:
    return json.dumps({
        "url": rec.url, "file": "pages/" + rec.relpath, "title": _page_label(rec),
        "depth": rec.depth, "status": rec.status, "kind": rec.kind,
    }, ensure_ascii=False)


def build_outputs(saver) -> dict:
    cfg = saver.cfg
    out = cfg.out_dir
    records = [r for r in saver.pages.values() if r.kind == "page"]
    records.sort(key=lambda r: r.relpath)
    blocked = [r for r in saver.pages.values() if r.kind == "blocked"]
    errors = [r for r in saver.pages.values() if r.kind == "error"]
    elapsed = int(time.time() - saver.started)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file() and "pages" in f.parts
               or f.is_file() and "assets" in f.parts)

    meta = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "start_urls": cfg.start_urls,
        "pages": len(records),
        "blocked": len(blocked),
        "errors": len(errors),
        "assets": saver.asset_count,
        "asset_bytes": saver.asset_bytes,
        "seconds": elapsed,
    }
    (out / "archive.json").write_text(
        json.dumps({**meta, "index": [r.as_dict() for r in records],
                    "blocked": [r.as_dict() for r in blocked],
                    "errors": [r.as_dict() for r in errors]}, indent=1, ensure_ascii=False),
        "utf-8")
    (out / "pages.json").write_text(
        json.dumps([r.as_dict() for r in records], indent=1, ensure_ascii=False), "utf-8")
    (out / "_styles.css").write_text(STYLE, "utf-8")
    (out / "_search.js").write_text(SEARCH_SCRIPT, "utf-8")
    (out / "_forms.html").write_text(_forms_page(), "utf-8")

    _write_index(out, cfg, records, blocked, errors, saver, meta)
    _write_menus(out, records, meta)
    _write_sitemap(out, records, blocked, errors, meta)
    _write_searchpage(out, records, meta)
    _write_readme(out, cfg, meta, saver)
    return meta


def _header(title: str, subtitle: str, meta: dict, relpath: str = "index.html") -> str:
    def rel(target: str) -> str:
        return _href_rel(relpath, target)

    return f"""<header><h1>{htmllib.escape(title)}</h1>
<div class="sub">{subtitle}</div>
<div class="stats">
<div class="stat"><b>{meta['pages']}</b><span>pages</span></div>
<div class="stat"><b>{meta['assets']}</b><span>files</span></div>
<div class="stat"><b>{meta['blocked']}</b><span>needed login</span></div>
<div class="stat"><b>{meta['errors']}</b><span>failed</span></div>
<div class="stat"><b>{meta['generated']}</b><span>saved</span></div>
</div>
</header>
<nav class="sub" style="margin-top:12px">
<a href="{rel('index.html')}">Home</a> ·
<a href="{rel('menus.html')}">Menus</a> ·
<a href="{rel('sitemap.html')}">All pages</a> ·
<a href="{rel('search.html')}">Search</a>
</nav>"""


def _write_index(out: Path, cfg, records, blocked, errors, saver, meta) -> None:
    roots = [r for r in records if r.depth == 0] or records[:12]
    sections = _top_pages(records)[:14]
    cards = []
    for rec in roots[:12]:
        cards.append(
            f'<div class="card"><h3><a href="{_href_rel("index.html", "pages/" + rec.relpath)}">'
            f'{htmllib.escape(_page_label(rec))}</a></h3>'
            f'<div class="url">{htmllib.escape(rec.url)}</div></div>'
        )
    sections_html = []
    for name, items in sections:
        links = "".join(
            f'<tr data-page data-search="{htmllib.escape(((_page_label(r)) + " " + r.url).lower(), quote=True)}">'
            f'<td><a href="{_href_rel("index.html", "pages/" + r.relpath)}">{htmllib.escape(_page_label(r))}</a></td>'
            f'<td><code>{htmllib.escape(r.url)}</code></td><td>{r.status}</td></tr>'
            for r in items[:40]
        )
        sections_html.append(
            f'<h2>{htmllib.escape(name)} <span class="pill">{len(items)}</span></h2>'
            f'<table><thead><tr><th>Page</th><th>URL</th><th>Status</th></tr></thead><tbody>{links}</tbody></table>'
        )
    warn = ""
    if blocked:
        warn = (f'<div class="warnbox">{len(blocked)} page(s) needed a login session and were not saved. '
                f'Run <code>streak-saver login</code> then <code>streak-saver crawl</code> again, '
                f'or crawl without <code>--no-login</code>. See <a href="sitemap.html">All pages</a> '
                f'for the list.</div>')
    body = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Streak.tech offline archive</title>
<link rel="stylesheet" href="_styles.css"></head><body>
{_header("Streak.tech — offline archive", f"Personal snapshot of {' , '.join(cfg.start_urls)} · written to local disk", meta)}
<main>
{warn}
<input type="search" id="q" placeholder="Filter pages by title or URL...">
<h2>Start here</h2><div class="grid">{''.join(cards)}</div>
<div id="empty" style="display:none" class="sub">No page matches that filter.</div>
{''.join(sections_html)}
</main>
<script src="_search.js"></script></body></html>"""
    (out / "index.html").write_text(body, "utf-8")


def _write_menus(out: Path, records, meta) -> None:
    tree: dict = {}
    for rec in records:
        node = tree
        segments = [s for s in rec.url.split("://", 1)[-1].split("/")[1:] if s]
        label_root = rec.url.split("://", 1)[-1].split("/")[0]
        node = node.setdefault(label_root, {})
        for seg in segments[:-1]:
            node = node.setdefault(seg + "/", {})
        node[segments[-1] if segments else ""] = rec

    def render(node: dict, depth: int = 0) -> str:
        rows = []
        for key in sorted(node, key=lambda k: (isinstance(node[k], dict), k)):
            value = node[key]
            if isinstance(value, dict):
                inner = render(value, depth + 1)
                rows.append(
                    f'<details {"open" if depth < 1 else ""}><summary>{htmllib.escape(key)}</summary>'
                    f'<div style="margin-left:14px">{inner}</div></details>'
                )
            else:
                rows.append(
                    f'<div data-page data-search="{htmllib.escape((_page_label(value) + " " + value.url).lower(), quote=True)}">'
                    f'<a href="pages/{value.relpath}">{htmllib.escape(_page_label(value))}</a> '
                    f'<span class="url sub">{htmllib.escape(value.url)}</span></div>'
                )
        return "".join(rows)

    body = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Menu map — Streak archive</title><link rel="stylesheet" href="_styles.css"></head><body>
{_header("Menu map", "Every menu, submenu and page found, grouped by URL path", meta, "menus.html")}
<main>
<input type="search" id="q" placeholder="Filter the menu tree...">
<p class="sub">This mirrors the site's navigation as discovered during the crawl. Click a folder to expand it.</p>
{render(tree)}
<div id="empty" style="display:none" class="sub">Nothing matches that filter.</div>
</main><script src="_search.js"></script></body></html>"""
    (out / "menus.html").write_text(body, "utf-8")


def _write_sitemap(out: Path, records, blocked, errors, meta) -> None:
    def rows(items, klass=""):
        out = []
        for rec in items:
            search = htmllib.escape((_page_label(rec) + " " + rec.url).lower(), quote=True)
            title = htmllib.escape(rec.title or "—")
            url = htmllib.escape(rec.url)
            open_link = f'<a href="pages/{rec.relpath}">open</a>' if rec.kind == "page" else ""
            status = htmllib.escape(str(rec.status or rec.kind))
            note = htmllib.escape(rec.error)
            out.append(
                f'<tr data-page data-search="{search}"><td>{title}</td>'
                f"<td><code>{url}</code></td><td>{open_link}</td>"
                f'<td><span class="pill {klass}">{status}</span></td><td>{note}</td></tr>'
            )
        return "".join(out)

    body = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>All pages — Streak archive</title><link rel="stylesheet" href="_styles.css"></head><body>
{_header("All pages", "Flat index of every URL the crawler saw, saved or otherwise", meta, "sitemap.html")}
<main><input type="search" id="q" placeholder="Search URL or title...">
<p class="sub" id="count"></p>
<h2>Saved <span class="pill ok">{len(records)}</span></h2>
<table><thead><tr><th>Title</th><th>Original URL</th><th></th><th>Status</th><th>Note</th></tr></thead>
<tbody>{rows(records, "ok")}</tbody></table>
<h2>Needed login / forbidden <span class="pill warn">{len(blocked)}</span></h2>
<table><thead><tr><th>Title</th><th>Original URL</th><th></th><th>Status</th><th>Note</th></tr></thead>
<tbody>{rows(blocked, "warn")}</tbody></table>
<h2>Failed <span class="pill err">{len(errors)}</span></h2>
<table><thead><tr><th>Title</th><th>Original URL</th><th></th><th>Status</th><th>Note</th></tr></thead>
<tbody>{rows(errors, "err")}</tbody></table>
</main><script src="_search.js"></script></body></html>"""
    (out / "sitemap.html").write_text(body, "utf-8")


def _write_searchpage(out: Path, records, meta) -> None:
    data = "[" + ",".join(
        json.dumps({"t": _page_label(r), "u": r.url, "f": "pages/" + r.relpath}, ensure_ascii=False)
        for r in records) + "]"
    body = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Search — Streak archive</title><link rel="stylesheet" href="_styles.css"></head><body>
{_header("Search", "Type to filter every saved page (works fully offline)", meta, "search.html")}
<main><input type="search" id="q" placeholder="Search titles and URLs...">
<p class="sub" id="count"></p><div id="results"></div></main>
<script>
var PAGES={data};
var q=document.getElementById('q'),r=document.getElementById('results'),c=document.getElementById('count');
function run(){{var v=q.value.trim().toLowerCase();
 var hits=PAGES.filter(function(p){{return !v||p.t.toLowerCase().indexOf(v)>-1||p.u.toLowerCase().indexOf(v)>-1;}}).slice(0,400);
 c.textContent=hits.length+' of '+PAGES.length+' pages';
 r.textContent='';
 hits.forEach(function(p){{
   var row=document.createElement('div'); row.setAttribute('data-page','');
   var a=document.createElement('a'); a.setAttribute('href',p.f); a.textContent=p.t;
   var s=document.createElement('span'); s.className='url sub'; s.textContent=' '+p.u;
   row.appendChild(a); row.appendChild(s); r.appendChild(row);
 }});}}
q.addEventListener('input',run);run();
</script></body></html>"""
    (out / "search.html").write_text(body, "utf-8")


def _forms_page() -> str:
    return """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Forms disabled in this archive</title><link rel="stylesheet" href="_styles.css"></head><body>
<header><h1>This form was disabled</h1>
<div class="sub">The archive is read-only, so submitting a form would have no effect anyway.</div></header>
<main><p>If you came here by submitting a search or filter on a saved page, go back and browse the
page again — the layout and data in the page itself are preserved.</p>
<p><a href="index.html">Back to the archive home</a> · <a href="menus.html">Menus</a> ·
<a href="sitemap.html">All pages</a></p></main></body></html>"""


def _write_readme(out: Path, cfg, meta, saver) -> None:
    text = f"""# Streak.tech offline archive

Saved {meta['pages']} pages and {meta['assets']} files on {meta['generated']}
from {', '.join(cfg.start_urls)}.

## How to read it

Open `index.html` in any browser. Everything works from your disk:
no internet connection is needed for saved pages, menus or search.

- `index.html`   overview + filter
- `menus.html`   the menu / submenu / page tree
- `sitemap.html` every URL, including pages that needed a login
- `search.html`  offline full-title search
- `pages/`       the saved pages, mirroring the site's URL paths
- `assets/`      css, js, images and fonts

## Notes

- Links between saved pages are relative, so you can move or copy this folder anywhere.
- Forms are turned into a friendly "read-only" page (`_forms.html`).
- A dark bar at the bottom of each page links back to the archive navigation.
- {meta['blocked']} page(s) needed a session the crawler did not have; {meta['errors']} failed.
  Re-run `streak-saver crawl --resume` with a logged-in session to pick those up.
- AJAX/JSON calls are not replayed: pages show the state of the data at crawl time.
"""
    (out / "README.md").write_text(text, "utf-8")


# ===========================================================================
# CRAWLER (queue, assets, resume, state)
# ===========================================================================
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
        return host_allowed(url_info(url).host, self.cfg.allowed_hosts)

    def page_relpath(self, url: str) -> str:
        return page_relpath(url)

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
                self.pages[canonical_key(rec.url)] = rec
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
        norm = normalize(url)
        if not norm:
            return False
        if not self.is_internal(norm):
            return False
        if should_skip_page(norm, self.cfg.exclude_patterns):
            return False
        if self.cfg.include_patterns and not any(re.search(p, norm, re.I) for p in self.cfg.include_patterns):
            return False
        key = canonical_key(norm)
        if key in self.pages or key in self.queued:
            return False
        if url_info(norm).is_asset:
            return False
        if depth > self.cfg.max_depth:
            return False
        self.queued[key] = depth
        self.queue.append((norm, depth, source))
        return True

    # ------------------------------------------------------------------ assets
    def asset(self, url: str, kind: str = "asset") -> str | None:
        """Download an asset (once) and return its path relative to the output root."""
        norm = normalize(url)
        if not norm:
            return None
        if not self.is_internal(norm) and not self.cfg.download_external_assets:
            return None
        key = canonical_key(norm)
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
        relpath = asset_relpath(url)
        ctype = resp.content_type
        if not relpath.rpartition(".")[2] or relpath.endswith(".bin"):
            relpath = relpath[: -len(".bin")] if relpath.endswith(".bin") else relpath
            relpath += guess_asset_extension(url, ctype)
        if ctype == "text/css" or relpath.endswith(".css"):
            css = decode_body(resp.body, resp.headers.get("content-type"))
            rewritten, _ = rewrite_css(css, url, self, relpath)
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
        key = canonical_key(url)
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
        if result.final_url and canonical_key(result.final_url) != key:
            redirected = normalize(result.final_url)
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
            norm = normalize(link, base=page_url)
            if not norm:
                continue
            if self.is_internal(norm):
                if not url_info(norm).is_asset:
                    internal_pages.append(norm)
                else:
                    assets.append(norm)
            else:
                external_links.append(norm)
        self.prefetch_assets([a for a in assets if a])

        # rewrite the saved copy (paths are relative to the output root)
        out_relpath = "pages/" + relpath
        html_text, stats, more = rewrite_document(
            result.html, page_url, out_relpath, self,
            forms_to="_forms.html",
            drop_scripts=self.cfg.drop_scripts,
        )
        for extra in more:
            if not self.is_internal(extra):
                continue
            if url_info(extra).is_asset:
                assets.append(extra)
            else:
                internal_pages.append(extra)
        html_text = inject_banner(
            html_text, title=record.title or url_info(url).path,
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
        norm = normalize(url)
        if not norm or not self.is_internal(norm):
            return None
        if url_info(norm).is_asset:
            return None
        if should_skip_page(norm, self.cfg.exclude_patterns):
            return None
        self.enqueue(norm, getattr(self, "_current_depth", 0), source="link")
        return "pages/" + page_relpath(norm)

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
                key = canonical_key(url)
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
        return build_outputs(self)


# ===========================================================================
# DEMO SITE - a fake streak.tech, used by `demo`
# ===========================================================================
def mock_html(title: str, body: str, menu_extra: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{title} | Streak</title>
<link rel="stylesheet" href="/static/app.css">
<script src="/static/app.js" defer></script></head>
<body><header><nav class="nav">
<a href="/dashboard">Dashboard</a>
<div class="dropdown"><button aria-haspopup="true" aria-expanded="false">Deals ▾</button>
<ul class="menu" hidden><li><a href="/deals/pipeline">Pipeline</a></li>
<li><a href="/deals/board">Board</a></li>
<li><a href="/deals/archive/2024">Archive 2024</a></li></ul></div>
<a href="/reports?range=30d">Reports</a>
<a href="/app#/contacts/list">Contacts (SPA)</a>
<a href="/settings/profile">Settings</a>
{menu_extra}
<form action="/logout" method="post"><button>Log out</button></form>
</nav></header><main>{body}</main>
<footer><img src="/static/logo.png" alt="logo"><a href="https://example.com/partner">Partner</a>
<a href="mailto:hi@example.com">Mail us</a></footer></body></html>"""


PAGES = {
    "/dashboard": mock_html("Dashboard", """
<h1>Dashboard</h1>
<div class="card" style="background-image:url('/static/hero.jpg')">Deals this month: 42</div>
<img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==" alt="pixel">
<img srcset="/static/hero.jpg 1x, /static/hero@2x.jpg 2x" src="/static/hero.jpg" alt="hero">
<iframe src="/embed/widget" title="widget"></iframe>
"""),
    "/deals/pipeline": mock_html("Pipeline", "<h1>Pipeline</h1><a href='/deals/pipeline?stage=new'>New stage</a>"
                                          "<a href='/deals/board'>Board</a><a href='/deals/contact/17'>Contact 17</a>"),
    "/deals/board": mock_html("Board", "<h1>Deals board</h1><a href='/deals/pipeline'>back</a>"),
    "/deals/archive/2024": mock_html("Archive 2024", "<h1>2024 archive</h1><a href='/deals/archive/2023'>2023</a>"),
    "/deals/archive/2023": mock_html("Archive 2023", "<h1>2023 archive</h1><a href='/deals/archive/2024'>2024</a>"),
    "/deals/contact/17": mock_html("Contact 17", "<h1>Contact 17</h1><a href='/settings/profile'>profile</a>"),
    "/reports": mock_html("Reports", "<h1>Reports (30d)</h1><a href='/reports?range=90d'>90d</a>"
                                 "<a href='/reports/export.csv'>Export CSV</a>"),
    "/settings/profile": mock_html("Profile", "<h1>Profile</h1><form action='/settings/profile' method='post'>"
                                          "<input name='name'><button>Save</button></form>"),
    "/embed/widget": mock_html("Widget", "<h1>Embedded widget</h1><p>no menu here</p>"),
    "/app": mock_html("App", "<h1>SPA shell</h1><div id=root></div>"
                         "<a href='/app#/contacts/list'>contacts</a><a href='/app#/deals/kanban'>kanban</a>"),
    "/logout": mock_html("Logged out", "<h1>Bye</h1>"),
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MockStreak/1.0"

    def log_message(self, *args):  # silence
        pass

    # ------------------------------------------------------------------ helpers
    def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8",
              headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _authed(self) -> bool:
        cookie = self.headers.get("Cookie") or ""
        return "session=mock-ok" in cookie

    def _login_page(self, error: str = "") -> bytes:
        msg = f"<p class='error'>{error}</p>" if error else ""
        return mock_html("Sign in", f"""
<div class="login"><h1>Welcome back</h1>{msg}
<p>Sign in to your Streak account to continue.</p>
<form action="/login" method="post">
<label>Email <input type="email" name="email"></label>
<label>Password <input type="password" name="password"></label>
<button type="submit">Sign in</button>
</form><a href="/forgot-password">Forgot password?</a></div>""").encode()

    # ------------------------------------------------------------------ routes
    def do_POST(self):  # noqa: N802
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode())
        if path == "/login":
            if form.get("password", [""])[0] == "letmein":
                self._send(302, b"", headers={
                    "Location": "/dashboard",
                    "Set-Cookie": "session=mock-ok; Path=/; HttpOnly; SameSite=Lax",
                })
            else:
                self._send(200, self._login_page("Wrong password"))
            return
        if path == "/logout":
            self._send(302, b"", headers={"Location": "/login",
                                          "Set-Cookie": "session=; Path=/; Max-Age=0"})
            return
        self._send(200, mock_html("Saved", "<h1>Saved</h1><a href='/dashboard'>dashboard</a>"))

    def do_GET(self):  # noqa: N802
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)

        if path == "/robots.txt":
            self._send(200, b"User-agent: *\nDisallow: /private\n", "text/plain")
            return
        if path == "/private/secret":
            self._send(403, b"<h1>nope</h1>")
            return
        if path == "/static/app.css":
            self._send(200, (b"body{font-family:sans-serif;margin:0}"
                             b".hero{background:url('/static/bg-pattern.png')}"
                             b"@import url('/static/fonts/font.css');"), "text/css")
            return
        if path == "/static/fonts/font.css":
            self._send(200, b"@font-face{font-family:x;src:url('/static/fonts/x.woff2')}",
                       "text/css")
            return
        if path == "/static/app.js":
            self._send(200, b"window.STREAK_ROUTES=['/deals/from-js','/reports/from-js'];\n"
                            b"document.addEventListener('DOMContentLoaded',()=>{});",
                       "application/javascript")
            return
        if path.startswith("/static/") and path.endswith((".png", ".jpg", ".woff2")):
            self._send(200, b"\x89PNG\r\n\x1a\nFAKEIMAGE", "image/png")
            return
        if path == "/reports/export.csv":
            self._send(200, b"a,b\n1,2\n", "text/csv")
            return
        if path == "/login" or (path == "/" and not self._authed()):
            self._send(200, self._login_page())
            return
        if path == "/forgot-password":
            self._send(200, mock_html("Reset", "<h1>Reset password</h1>").encode())
            return
        if not self._authed():
            self._send(302, b"", headers={"Location": "/login?next=" + path})
            return
        if path in ("/", "/dashboard"):
            self._send(200, PAGES["/dashboard"].encode())
            return
        if path == "/reports":
            body = PAGES["/reports"]
            rng = (query.get("range") or ["30d"])[0]
            body = body.replace("Reports (30d)", f"Reports ({rng})")
            self._send(200, body.encode())
            return
        if path.rstrip("/") in ("/deals/from-js", "/reports/from-js"):
            self._send(200, mock_html("From JS", f"<h1>route {path}</h1>").encode())
            return
        page = PAGES.get(path) or PAGES.get(path.rstrip("/"))
        if page:
            self._send(200, page.encode())
            return
        self._send(404, mock_html("Not found", f"<h1>404 {path}</h1>").encode())


class MockSite:
    def __init__(self, port: int = 0):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.httpd.server_address[1]
        self.thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "MockSite":
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        time.sleep(0.2)
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

# ===========================================================================
# OFFLINE LINK CHECKER
# ===========================================================================
VERIFY_URL_ATTRS = ("href", "src", "poster", "data-src", "action")


@dataclass
class VerifyResult:
    html_files: int = 0
    css_files: int = 0
    local_refs: int = 0
    ok_refs: int = 0
    missing: list[str] = field(default_factory=list)
    external: list[str] = field(default_factory=list)
    empty: list[tuple[str, int]] = field(default_factory=list)


def _resolve(base_file: Path, ref: str) -> Path | None:
    ref = ref.strip()
    if not ref or ref.startswith(("#", "data:", "mailto:", "tel:", "javascript:", "blob:")):
        return None
    parts = urlsplit(ref)
    if parts.scheme in ("http", "https") or ref.startswith("//"):
        return None
    path = unquote(parts.path)
    if not path:
        return None
    target = (base_file.parent / path).resolve()
    if parts.query and not target.exists():
        # query-variant files are stored with a suffix; try the closest match
        stem = target.name.rsplit(".", 1)[0]
        for candidate in target.parent.glob(stem + "__*"):
            return candidate
    return target


def verify(out_dir: Path | str, limit: int = 30) -> VerifyResult:
    out = Path(out_dir)
    result = VerifyResult()
    html_files = sorted(list(out.glob("pages/**/*.html")) + list(out.glob("*.html")))
    css_files = sorted(out.glob("assets/**/*.css"))
    result.html_files = len(html_files)
    result.css_files = len(css_files)

    for file in html_files:
        try:
            text = file.read_text("utf-8", errors="replace")
        except OSError:
            continue
        tree = TreeBuilder().parse(text)
        refs: list[str] = []
        for node in tree.walk():
            if node.kind != "tag":
                continue
            if node.tag in ("script", "noscript", "template", "title"):
                continue  # markup inside JS strings is not real markup
            for attr in VERIFY_URL_ATTRS:
                value = node.get(attr)
                if value:
                    refs.append(value)
            for attr in ("srcset", "data-srcset"):
                value = node.get(attr)
                if value:
                    refs.extend(c.strip().split()[0] for c in value.split(",") if c.strip())
            style = node.get("style")
            if style:
                refs.extend(m.group(2) for m in CSS_URL_RE.finditer(style))
            if node.tag == "style":
                for child in node.children:
                    if child.kind == "text":
                        refs.extend(m.group(2) for m in CSS_URL_RE.finditer(child.data))
        if len(text) < 400:
            result.empty.append((str(file.relative_to(out)), len(text)))
        for ref in refs:
            if ref.startswith(("http://", "https://", "//")):
                result.external.append(ref)
                continue
            target = _resolve(file, ref)
            if target is None:
                continue
            result.local_refs += 1
            if target.exists():
                result.ok_refs += 1
            else:
                result.missing.append(f"{file.relative_to(out)} -> {ref}")

    for file in css_files:
        try:
            text = file.read_text("utf-8", errors="replace")
        except OSError:
            continue
        for match in list(CSS_URL_RE.finditer(text)) + list(CSS_IMPORT_RE.finditer(text)):
            ref = match.group(2)
            if ref.startswith(("http://", "https://", "//", "data:")):
                result.external.append(ref)
                continue
            target = _resolve(file, ref)
            if target is None:
                continue
            result.local_refs += 1
            if target.exists():
                result.ok_refs += 1
            else:
                result.missing.append(f"{file.relative_to(out)} -> {ref}")
    return result


def print_report(result: VerifyResult, limit: int = 30) -> bool:
    pct = (result.ok_refs / result.local_refs * 100) if result.local_refs else 100.0
    print(f"  html files checked : {result.html_files}")
    print(f"  css files checked  : {result.css_files}")
    print(f"  local references   : {result.local_refs} ({result.ok_refs} resolve, {pct:.1f}%)")
    print(f"  broken references  : {len(result.missing)}")
    print(f"  live http(s) left  : {len(set(result.external))} unique")
    if result.empty:
        print(f"  suspiciously small : {len(result.empty)} page(s)")
        for name, size in result.empty[:limit]:
            print(f"      {name} ({size} bytes)")
    for item in result.missing[:limit]:
        print(f"      MISSING {item}")
    if len(result.missing) > limit:
        print(f"      ... and {len(result.missing) - limit} more")
    ok = not result.missing and not result.empty
    print("  " + ("OK - every local link resolves" if ok else "issues found (see above)"))
    return ok


# ===========================================================================
# COMMAND LINE AND INTERACTIVE MENU
# ===========================================================================
BANNER = r"""
   ____  _                 _     ____
  / ___|| |_ _ __ ___  ___| | __/ ___|  __ ___   _____ _ __
  \___ \| __| '__/ _ \/ _ \ |/ /\___ \ / _` \ \ / / _ \ '__|
   ___) | |_| | |  __/  __/   <  ___) | (_| |\ V /  __/ |
  |____/ \__|_|  \___|\___|_|\_\|____/ \__,_| \_/ \___|_|
        offline archive builder for streak.tech
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="streak-saver",
        description="Download streak.tech (including the logged-in dashboard) into a "
                    "browsable offline copy.",
    )
    parser.add_argument("--version", action="version", version=f"streak-saver {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--start-url", action="append", dest="start_urls",
                       help=f"page to start from (default {DEFAULT_START_URLS[0]}); repeatable")
        p.add_argument("--login-url", default=DEFAULT_LOGIN_URL, help="login page URL")
        p.add_argument("-o", "--out", default="streak-site", help="output folder (default: streak-site)")
        p.add_argument("--session", default="session.json",
                       help="file holding the saved login session (default: session.json)")
        p.add_argument("--engine", choices=["auto", "playwright", "static"], default="auto",
                       help="auto = use Playwright when installed (default)")
        p.add_argument("--max-pages", type=int, default=5000, help="page limit (default 5000)")
        p.add_argument("--max-depth", type=int, default=12, help="link depth limit (default 12)")
        p.add_argument("--delay", type=float, default=0.35, help="seconds between pages (default 0.35)")
        p.add_argument("--workers", type=int, default=4, help="parallel asset downloads (default 4)")
        p.add_argument("--timeout", type=int, default=45, help="per-page timeout in seconds")
        p.add_argument("--no-robots", action="store_true", help="ignore robots.txt")
        p.add_argument("--no-resume", action="store_true", help="start over instead of resuming")
        p.add_argument("--include", action="append", default=[], metavar="REGEX",
                       help="only crawl URLs matching this regex (repeatable)")
        p.add_argument("--exclude", action="append", default=[], metavar="REGEX",
                       help="skip URLs matching this regex (repeatable)")
        p.add_argument("--seed", action="append", default=[], metavar="URL",
                       help="extra URL to crawl first, e.g. your dashboard (repeatable)")
        p.add_argument("--no-login", action="store_true", help="crawl without logging in")
        p.add_argument("--headed", action="store_true", help="show the browser window while crawling")
        p.add_argument("--no-menus", action="store_true", help="do not open dropdown/hover menus")
        p.add_argument("--no-scroll", action="store_true", help="do not scroll pages for lazy content")
        p.add_argument("--save-api", action="store_true", help="also save JSON/XHR responses to _api/")
        p.add_argument("--ignore-cert", action="store_true", default=True,
                       help="ignore TLS certificate errors (default on)")
        p.add_argument("--strict-cert", action="store_true", help="verify TLS certificates")
        p.add_argument("--zip", action="store_true", help="also produce streak-site.zip")
        p.add_argument("-v", "--verbose", action="store_true", help="more logging")
        p.add_argument("--no-banner", action="store_true", help="omit the archive notice bar")
        p.add_argument("--keep-js", action="store_true",
                       help="keep the site's JavaScript (default: strip it, so saved pages "
                            "keep showing their captured content instead of booting an empty app)")
        p.add_argument("--no-js", action="store_true", help="same as the default (strip scripts)")

    login = sub.add_parser("login", help="log in once in a real browser and save the session")
    common(login)

    crawl = sub.add_parser("crawl", help="download the site")
    common(crawl)
    crawl.add_argument("--logged-in-selector", default=None,
                       help="CSS selector that only exists when logged in (optional)")
    crawl.add_argument("--logged-in-text", action="append", default=[],
                       help="text that only appears when logged in (repeatable)")

    doctor = sub.add_parser("doctor", help="check Python, Playwright and browser availability")
    doctor.add_argument("--engine", default="auto")
    doctor.add_argument("--test-url", default="https://www.streak.tech/")

    demo = sub.add_parser("demo", help="run the crawler against a built-in fake site (no internet)")
    demo.add_argument("-o", "--out", default="demo-site")
    demo.add_argument("--zip", action="store_true")
    demo.add_argument("-v", "--verbose", action="store_true")

    verify = sub.add_parser("verify", help="check every local link in an archive resolves")
    verify.add_argument("-o", "--out", default="streak-site")
    verify.add_argument("--limit", type=int, default=30)

    menu = sub.add_parser("menu", help="interactive menu (what the Windows launcher opens)")
    menu.add_argument("-o", "--out", default="streak-site")
    menu.add_argument("--session", default="session.json")

    build = sub.add_parser("build", help="rebuild index/menus/sitemap from a finished crawl")
    build.add_argument("-o", "--out", default="streak-site")

    return parser


def config_from_args(args) -> Config:
    cfg = Config()
    if getattr(args, "start_urls", None):
        cfg.start_urls = args.start_urls
    # crawl the host(s) the user pointed at, plus their subdomains
    hosts = set()
    for url in cfg.start_urls:
        host = (url_info(url).host or "").removeprefix("www.")
        if not host:
            continue
        hosts.add(host)
        if "." in host and not host.replace(".", "").isdigit():
            hosts.add("*." + host)
    if hosts:
        cfg.allowed_hosts = hosts
    cfg.login_url = getattr(args, "login_url", cfg.login_url)
    cfg.out_dir = Path(getattr(args, "out", "streak-site"))
    cfg.session_file = Path(getattr(args, "session", "session.json"))
    cfg.engine = getattr(args, "engine", "auto")
    cfg.max_pages = getattr(args, "max_pages", cfg.max_pages)
    cfg.max_depth = getattr(args, "max_depth", cfg.max_depth)
    cfg.delay = getattr(args, "delay", cfg.delay)
    cfg.workers = max(1, getattr(args, "workers", cfg.workers))
    cfg.timeout_ms = getattr(args, "timeout", 45) * 1000
    cfg.robots = not getattr(args, "no_robots", False)
    cfg.resume = not getattr(args, "no_resume", False)
    cfg.seeds = getattr(args, "seed", [])
    cfg.include_patterns = getattr(args, "include", [])
    cfg.exclude_patterns = getattr(args, "exclude", [])
    cfg.interactive_login = not getattr(args, "no_login", False)
    cfg.headless = not getattr(args, "headed", False)
    cfg.expand_menus = not getattr(args, "no_menus", False)
    cfg.click_menus = not getattr(args, "no_menus", False)
    cfg.scroll_steps = 0 if getattr(args, "no_scroll", False) else 3
    cfg.save_api = getattr(args, "save_api", False)
    cfg.ignore_tls_errors = not getattr(args, "strict_cert", False)
    cfg.zip_output = getattr(args, "zip", False)
    cfg.verbose = getattr(args, "verbose", False)
    cfg.banner = not getattr(args, "no_banner", False)
    cfg.drop_scripts = not getattr(args, "keep_js", False)
    selector = getattr(args, "logged_in_selector", None)
    if selector:
        cfg.logged_in_selector = selector
    extra_text = getattr(args, "logged_in_text", None) or []
    cfg.logged_in_text = list(dict.fromkeys(cfg.logged_in_text + [t for t in extra_text if t]))
    return cfg


def cmd_login(args) -> int:
    cfg = config_from_args(args)
    cfg.headless = False

    if not playwright_available():
        print("\n  Playwright is required for the interactive login.\n"
              "  Install it with:\n"
              "      pip install playwright\n"
              "      python -m playwright install chromium\n")
        return 2
    engine = make_engine(cfg)
    ok = False
    try:
        ok = engine.login_flow()
    finally:
        if not cfg.keep_browser_open:
            engine.close()
    return 0 if ok else 1


def cmd_crawl(args) -> int:
    cfg = config_from_args(args)
    cfg.ensure_dirs()

    if (cfg.interactive_login and playwright_available()
            and cfg.engine != "static" and not cfg.session_file.exists()):
        # the login step needs a real window; crawling in it afterwards is fine
        if cfg.headless:
            print("  no saved session yet - opening a visible browser so you can log in")
        cfg.headless = False
    engine = make_engine(cfg)
    saver = Saver(cfg, engine)
    login_needed = False
    try:
        if cfg.interactive_login and engine.name == "playwright":
            if engine.load_session():
                pass
            else:
                print("\n  No usable saved session. Opening a browser so you can log in.")
                engine.login_flow()
            landing = getattr(engine, "landing_url", None)
            if landing and landing not in cfg.start_urls and landing not in cfg.seeds:
                # whatever page the login landed on is almost always the dashboard
                cfg.seeds.insert(0, landing)
                print(f"  will start from your post-login page: {landing}")
        elif cfg.interactive_login and engine.name == "static":
            if not engine.load_session():
                print("\n  Static engine has no session. Pages behind the login will be skipped.")
                print("  Run `streak-saver login` (needs Playwright) to save one, or pass --no-login.")
        saver.run()
        meta = saver.finish()
        login_needed = meta["blocked"] > 0
    finally:
        engine.close()
    summarize(meta, cfg)
    if cfg.zip_output:
        archive = shutil.make_archive(str(cfg.out_dir.resolve()), "zip", cfg.out_dir)
        print(f"  zip written: {archive}")
    if login_needed:
        print("\n  Some pages required a login. Run `streak-saver login`, then `streak-saver crawl`")
        print("  again (it resumes) to fill in the gaps.")
    return 0


def cmd_doctor(args) -> int:
    print(BANNER)
    ok = True
    print(f"  python            {sys.version.split()[0]}  ({sys.executable})")
    print(f"  streak-saver      {VERSION}")

    pw = playwright_available()
    print(f"  playwright        {'installed' if pw else 'NOT installed'}")
    if pw:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                for channel in ("chrome", "msedge", None):
                    try:
                        browser = p.chromium.launch(channel=channel, headless=True)
                        name = channel or "bundled chromium"
                        print(f"  browser           {name} ok ({browser.version})")
                        browser.close()
                        break
                    except Exception:  # noqa: BLE001
                        continue
                else:
                    print("  browser           none found - run: python -m playwright install chromium")
                    ok = False
        except Exception as exc:  # noqa: BLE001
            print(f"  browser           error: {exc}")
            ok = False
    else:
        print("  install with:     pip install playwright && python -m playwright install chromium")
    import urllib.request

    for url in (args.test_url, "https://cdn.playwright.dev/", "https://pypi.org/simple/"):
        started = time.time()
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "StreakSaver-doctor"})
            with urllib.request.urlopen(request, timeout=12) as response:
                print(f"  network           {url} -> HTTP {response.status} "
                      f"({int((time.time() - started) * 1000)} ms)")
        except Exception as exc:  # noqa: BLE001
            print(f"  network           {url} -> FAILED ({type(exc).__name__}: {exc})")
            ok = False
    print("\n  " + ("all good - run `streak-saver login`" if ok else "fix the items marked above"))
    return 0 if ok else 1


def cmd_demo(args) -> int:

    print(BANNER)
    with MockSite() as site:
        print(f"  mock site on {site.url} (login password: letmein)")
        cfg = Config()
        cfg.start_urls = [site.url + "/"]
        cfg.login_url = site.url + "/login"
        cfg.allowed_hosts = {"127.0.0.1", "localhost"}
        cfg.engine = "static"
        cfg.out_dir = Path(args.out)
        cfg.zip_output = args.zip
        cfg.verbose = args.verbose
        cfg.delay = 0
        cfg.robots = True
        cfg.ensure_dirs()
        engine = StaticEngine(cfg)
        engine.fetcher._add_cookies([{"name": "session", "value": "mock-ok",
                                      "domain": "127.0.0.1", "path": "/"}])
        saver = Saver(cfg, engine)
        saver.run()
        meta = saver.finish()
    summarize(meta, cfg)
    if cfg.zip_output:
        archive = shutil.make_archive(str(cfg.out_dir.resolve()), "zip", cfg.out_dir)
        print(f"  zip written: {archive}")
    return 0


def cmd_build(args) -> int:
    import json

    out = Path(args.out)
    state = out / ".streak-saver" / "state.json"
    if not state.exists():
        print(f"  no crawl state in {out}")
        return 1
    data = json.loads(state.read_text("utf-8"))
    cfg = Config()
    cfg.out_dir = out

    class FakeSaver:
        pass

    saver = FakeSaver()
    saver.cfg = cfg
    saver.started = time.time()
    saver.asset_count = len(data.get("assets", {}))
    saver.asset_bytes = 0

    saver.pages = {}
    for item in data.get("pages", []):
        rec = PageRecord(url=item["url"], relpath=item["file"].removeprefix("pages/"),
                         title=item.get("title", ""), status=item.get("status", 200),
                         depth=item.get("depth", 0), kind=item.get("kind", "page"),
                         assets=item.get("assets", 0), error=item.get("error", ""))
        saver.pages[item["url"]] = rec
    meta = build_outputs(saver)
    summarize(meta, cfg)
    return 0


MENU = """
  What do you want to do?

    1  Log in once in a browser (saves your session)
    2  Download everything - all pages, menus, dashboard (recommended)
    3  Open the downloaded site
    4  Check the archive for broken links
    5  Update an existing archive (resume / pick up new pages)
    6  Run the offline self-test (no internet, fake site)
    7  Health check (Python / Playwright / network)
    8  Quit
"""


def _ask(prompt: str, default: str = "") -> str:
    try:
        value = input(prompt).strip()
    except EOFError:
        return default
    return value or default


def cmd_menu(args) -> int:
    print(BANNER)
    while True:
        print(MENU)
        choice = _ask("  Choose 1-8 then press Enter: ")
        out = args.out
        if choice == "1":
            sys.argv = ["streak-saver", "login", "--session", args.session]
            cmd_login(build_parser().parse_args(sys.argv[1:]))
        elif choice == "2":
            extra = _ask("  Extra page to include (e.g. https://www.streak.tech/deshboard), "
                         "or Enter to skip: ")
            argv = ["crawl", "--out", out, "--session", args.session, "--zip"]
            if extra:
                argv += ["--seed", extra]
            print("\n  Downloading. Keep this window open. Ctrl+C stops safely (resume later).")
            try:
                cmd_crawl(build_parser().parse_args(argv))
            except KeyboardInterrupt:
                print("\n  stopped - run option 5 to continue where it left off")
        elif choice == "3":
            if (Path(out) / "index.html").exists():
                # viewer.py serves the folder so relative links behave exactly as online
                viewer = Path(__file__).with_name("viewer.py")
                print("  opening the archive - close the viewer window when done")
                if viewer.exists():
                    import subprocess

                    subprocess.run([sys.executable, str(viewer), "--out", out])
                else:
                    import webbrowser

                    webbrowser.open((Path(out) / "index.html").resolve().as_uri())
            else:
                print(f"  nothing downloaded yet in {Path(out).resolve()}")
        elif choice == "4":

            print_report(verify(Path(out)))
        elif choice == "5":
            argv = ["crawl", "--out", out, "--session", args.session]
            cmd_crawl(build_parser().parse_args(argv))
        elif choice == "6":
            cmd_demo(build_parser().parse_args(["demo"]))
        elif choice == "7":
            cmd_doctor(build_parser().parse_args(["doctor"]))
        elif choice in ("8", "q", "quit", "exit", ""):
            print("  bye")
            return 0
        else:
            print("  please type a number from the menu")
        print()


def cmd_verify(args) -> int:

    out = Path(args.out)
    if not out.exists():
        print(f"  {out} does not exist")
        return 1
    print(f"\n  verifying {out.resolve()}")
    return 0 if print_report(verify(out), args.limit) else 1


def summarize(meta: dict, cfg: Config) -> None:
    mb = meta["asset_bytes"] / (1024 * 1024)
    print("\n  " + "-" * 62)
    print(f"  saved {meta['pages']} pages, {meta['assets']} files ({mb:.1f} MB) "
          f"in {meta['seconds']}s")
    print(f"  needed login: {meta['blocked']}    failed: {meta['errors']}")
    print(f"  open this file:  {(cfg.out_dir / 'index.html').resolve()}")
    print("  " + "-" * 62)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        argv = ["menu"]          # double-clicking the file opens the menu
    args = parser.parse_args(argv)
    if args.command == "login":
        print(BANNER)
        return cmd_login(args)
    if args.command == "crawl":
        print(BANNER)
        return cmd_crawl(args)
    if args.command == "demo":
        return cmd_demo(args)
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "build":
        return cmd_build(args)
    if args.command == "verify":
        return cmd_verify(args)
    if args.command == "menu":
        return cmd_menu(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
