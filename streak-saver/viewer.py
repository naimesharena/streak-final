#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""viewer.py - open a downloaded streak.tech archive offline.

This is the second, tiny file. It only OPENS the saved pages; it never downloads
anything and needs no internet.

    python viewer.py                 # open ./streak-site in your browser
    python viewer.py -o my-archive   # a folder produced by streak_saver.py crawl
    python viewer.py --list          # just list the saved pages
    python viewer.py --find invoice  # search the saved pages

Why a server: pages opened with file:// are affected by browser rules that can
hide content or block relative links. This serves the folder on 127.0.0.1, so the
archive behaves exactly like the original site. Close the window (or press
Ctrl+C) to stop it.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import socket
import sys
import threading
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit


class ArchiveHandler(SimpleHTTPRequestHandler):
    """Static file server that is friendly to archives."""

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".json": "application/json",
        ".svg": "image/svg+xml",
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".md": "text/markdown; charset=utf-8",
    }

    def log_message(self, fmt: str, *args) -> None:  # keep the console quiet
        return

    def do_GET(self) -> None:  # noqa: N802
        path = unquote(urlsplit(self.path).path)
        if path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/index.html")
            self.end_headers()
            return
        target = (Path(self.directory) / path.lstrip("/")).resolve()
        try:
            target.relative_to(Path(self.directory).resolve())
        except ValueError:
            self.send_error(403, "outside the archive")
            return
        if target.is_dir():
            index = target / "index.html"
            if index.exists():
                self.send_response(302)
                self.send_header("Location", path.rstrip("/") + "/index.html")
                self.end_headers()
                return
        if not target.exists():
            self.send_missing(path)
            return
        return super().do_GET()

    def send_missing(self, path: str) -> None:
        """A helpful 404 instead of a bare error page."""
        body = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Not saved: {html.escape(path)}</title>
<style>body{{background:#0b1020;color:#e8ecf8;font:15px/1.6 system-ui,sans-serif;
padding:40px;max-width:760px;margin:auto}}a{{color:#7aa2ff}}
code{{background:#18213a;padding:2px 6px;border-radius:4px}}</style></head><body>
<h1>This page is not in the archive</h1>
<p><code>{html.escape(path)}</code></p>
<p>It may not have been crawled (a page behind a login, an action button, or an
external site). Try the archive index, the menu tree or the full list:</p>
<p><a href="/index.html">Archive home</a> ·
<a href="/menus.html">Menus</a> ·
<a href="/sitemap.html">All pages</a> ·
<a href="/search.html">Search</a></p>
</body></html>"""
        data = body.encode("utf-8")
        self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def find_archive(start: Path) -> Path | None:
    """Locate an archive folder from the current directory or a sibling."""
    candidates = [start, *start.parents[:2]]
    for base in candidates:
        for name in ("streak-site", "site", "archive", "demo-site"):
            candidate = base / name
            if (candidate / "index.html").exists():
                return candidate
    if (start / "index.html").exists():
        return start
    return None


def page_index(root: Path) -> list[dict]:
    """Read the crawl index written by streak_saver.py (no crawl needed here)."""
    for name in ("pages.json", "archive.json"):
        path = root / name
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            data = data.get("index", [])
        if isinstance(data, list) and data:
            return data
    # fall back to the files on disk
    pages = []
    for file in sorted((root / "pages").rglob("*.html")):
        pages.append({"title": file.stem, "url": "", "file": file.relative_to(root).as_posix()})
    return pages


def _search(pages: list[dict], needle: str) -> list[dict]:
    needle = needle.lower()
    hits = []
    for page in pages:
        haystack = f"{page.get('title', '')} {page.get('url', '')}".lower()
        if needle in haystack:
            hits.append(page)
    return hits


def cmd_list(root: Path, needle: str | None, limit: int) -> int:
    pages = page_index(root)
    if needle:
        pages = _search(pages, needle)
    print(f"\n  {len(pages)} page(s) in {root.resolve()}\n")
    for page in pages[:limit]:
        title = (page.get("title") or page.get("file") or "")[:58]
        url = page.get("url") or page.get("file") or ""
        print(f"    {title:<58}  {url[:70]}")
    if len(pages) > limit:
        print(f"    ... and {len(pages) - limit} more (use --limit)")
    print()
    return 0


def cmd_open(root: Path, port: int, no_browser: bool) -> int:
    if not (root / "index.html").exists() and not (root / "pages").exists():
        print(f"  {root} does not look like an archive (no index.html or pages/).")
        print("  Download one first:  python streak_saver.py crawl --zip")
        return 1

    handler = partial(ArchiveHandler, directory=str(root))
    server = None
    for candidate in ([port] if port else []) + [0, 8765, 8766, 8899]:
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), handler)
            break
        except OSError:
            continue
    if server is None:
        print("  could not find a free local port")
        return 1

    address = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    pages = page_index(root)
    print("\n  Streak.tech offline archive")
    print(f"  folder : {root.resolve()}")
    print(f"  pages  : {len(pages)}")
    print(f"  open   : {address}")
    print("\n  Close this window (or press Ctrl+C) when you are done.\n")
    if not no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(address)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  stopped")
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="viewer.py",
        description="Open a downloaded streak.tech archive offline (no internet needed).",
    )
    parser.add_argument("-o", "--out", default=None,
                        help="archive folder (default: auto-detect streak-site/)")
    parser.add_argument("-p", "--port", type=int, default=0, help="port (default: any free one)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    parser.add_argument("--list", action="store_true", help="list saved pages and exit")
    parser.add_argument("--find", default=None, metavar="TEXT", help="search saved pages and exit")
    parser.add_argument("--limit", type=int, default=60, help="how many rows to print")
    parser.add_argument("--version", action="version", version="streak-saver viewer 1.0.0")
    args = parser.parse_args(argv)

    root = Path(args.out) if args.out else find_archive(Path.cwd())
    if root is None:
        print("  No archive found. Looked for ./streak-site/index.html")
        print("  Point at the folder with:  python viewer.py -o <folder>")
        return 1
    root = root.expanduser()
    if not root.is_dir():
        print(f"  {root} is not a folder")
        return 1
    if args.list or args.find:
        return cmd_list(root, args.find, args.limit)
    try:
        socket.gethostbyname("127.0.0.1")
    except OSError:
        pass
    return cmd_open(root, args.port, args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
