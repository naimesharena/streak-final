"""A tiny fake "streak.tech" so the whole pipeline can be tested offline.

Serves a login form, a cookie-gated dashboard, nested menu pages, an SPA-style
hash route, CSS, JS and images — everything a real crawl has to survive.
"""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


def _html(title: str, body: str, menu_extra: str = "") -> str:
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
    "/dashboard": _html("Dashboard", """
<h1>Dashboard</h1>
<div class="card" style="background-image:url('/static/hero.jpg')">Deals this month: 42</div>
<img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==" alt="pixel">
<img srcset="/static/hero.jpg 1x, /static/hero@2x.jpg 2x" src="/static/hero.jpg" alt="hero">
<iframe src="/embed/widget" title="widget"></iframe>
"""),
    "/deals/pipeline": _html("Pipeline", "<h1>Pipeline</h1><a href='/deals/pipeline?stage=new'>New stage</a>"
                                          "<a href='/deals/board'>Board</a><a href='/deals/contact/17'>Contact 17</a>"),
    "/deals/board": _html("Board", "<h1>Deals board</h1><a href='/deals/pipeline'>back</a>"),
    "/deals/archive/2024": _html("Archive 2024", "<h1>2024 archive</h1><a href='/deals/archive/2023'>2023</a>"),
    "/deals/archive/2023": _html("Archive 2023", "<h1>2023 archive</h1><a href='/deals/archive/2024'>2024</a>"),
    "/deals/contact/17": _html("Contact 17", "<h1>Contact 17</h1><a href='/settings/profile'>profile</a>"),
    "/reports": _html("Reports", "<h1>Reports (30d)</h1><a href='/reports?range=90d'>90d</a>"
                                 "<a href='/reports/export.csv'>Export CSV</a>"),
    "/settings/profile": _html("Profile", "<h1>Profile</h1><form action='/settings/profile' method='post'>"
                                          "<input name='name'><button>Save</button></form>"),
    "/embed/widget": _html("Widget", "<h1>Embedded widget</h1><p>no menu here</p>"),
    "/app": _html("App", "<h1>SPA shell</h1><div id=root></div>"
                         "<a href='/app#/contacts/list'>contacts</a><a href='/app#/deals/kanban'>kanban</a>"),
    "/logout": _html("Logged out", "<h1>Bye</h1>"),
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
        return _html("Sign in", f"""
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
        self._send(200, _html("Saved", "<h1>Saved</h1><a href='/dashboard'>dashboard</a>"))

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
            self._send(200, _html("Reset", "<h1>Reset password</h1>").encode())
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
            self._send(200, _html("From JS", f"<h1>route {path}</h1>").encode())
            return
        page = PAGES.get(path) or PAGES.get(path.rstrip("/"))
        if page:
            self._send(200, page.encode())
            return
        self._send(404, _html("Not found", f"<h1>404 {path}</h1>").encode())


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


if __name__ == "__main__":
    import sys

    with MockSite(int(sys.argv[1]) if len(sys.argv) > 1 else 8765) as site:
        print(f"mock streak.tech on {site.url}  (password: letmein)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
