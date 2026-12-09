"""URL normalisation, filtering and URL -> local-file mapping.

Everything in this module is pure (no I/O) so it can be unit tested.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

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


def info(url: str) -> UrlInfo:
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
    u = info(url)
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
    u = info(url)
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
    u = info(url)
    host = u.host.removeprefix("www.")
    path = u.path.rstrip("/") or "/"
    key = f"{host}{path}"
    if u.query:
        key += "?" + u.query
    if u.fragment:
        key += "#" + u.fragment
    return key.lower()
