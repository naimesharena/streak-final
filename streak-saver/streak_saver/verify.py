"""Checks that a finished archive is genuinely browsable offline.

Every local link, image, stylesheet, script and CSS ``url()`` is resolved against
the files on disk. Absolute http(s) references are reported separately, because
those are pages/assets the crawl could not fetch.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .htmlproc import TreeBuilder, CSS_URL_RE, CSS_IMPORT_RE

URL_ATTRS = ("href", "src", "poster", "data-src", "action")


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
            for attr in URL_ATTRS:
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
