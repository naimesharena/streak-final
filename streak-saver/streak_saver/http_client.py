"""Small stdlib HTTP client used for assets, CSS and the no-browser engine."""

from __future__ import annotations

import gzip
import ssl
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from http.cookiejar import Cookie, CookieJar
from typing import Iterable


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
