"""Tolerant HTML parsing, serialisation and offline link rewriting.

The site is a single-page app, so we never rely on the browser's serialiser output
being well formed: we parse it with a forgiving tree builder, rewrite every link,
asset reference and form action, then serialise it back out.
"""

from __future__ import annotations

import html as htmllib
import posixpath
import re
from dataclasses import dataclass, field
from typing import Callable, Iterable, Protocol
from urllib.parse import urlsplit

from . import urls as U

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
        target = U.normalize(raw, base=css_url)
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
        target = U.normalize(raw, base=css_url)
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
                page_url = U.normalize(href, base=page_url) or page_url
            node.parent and node.parent.children.remove(node)

    def resolve_attr(node: Node, attr: str, mode: str) -> None:
        raw = node.get(attr)
        if raw is None or raw.strip() == "":
            return
        if raw.strip().startswith(("#", "javascript:", "mailto:", "tel:", "data:", "blob:", "sms:")):
            return
        target = U.normalize(raw, base=page_url)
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
            info = U.info(target)
            if info.is_asset:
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
            target = U.normalize(url, base=page_url)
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
                    target = U.normalize(m.group(1), base=page_url)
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
    info = U.info(page_url)
    label = htmllib.escape(info.path + (("#" + info.fragment) if info.fragment else ""))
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
    norm = U.normalize(url)
    if not norm:
        return None
    if urlsplit(norm).path in ("", "/") and urlsplit(norm).query == "":
        pass
    return norm


def guess_asset_extension(url: str, content_type: str) -> str:
    """Pick a file extension for a downloaded asset when the URL has none."""
    ext = U.splitext(U.info(url).path)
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
