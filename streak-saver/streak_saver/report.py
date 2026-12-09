"""Generates the offline navigation layer: index.html, menus.html, sitemap.html."""

from __future__ import annotations

import html
import json
import posixpath
import re
import time
from collections import defaultdict
from pathlib import Path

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


def _rel(from_relpath: str, to_relpath: str) -> str:
    return posixpath.relpath(to_relpath, posixpath.dirname(from_relpath) or ".").replace("\\", "/")


def inject_banner(doc: str, *, title: str, original_url: str, relpath: str,
                  internal_note: str = "") -> str:
    """Add a fixed notice bar with links back to the archive navigation."""
    label = html.escape(title or "page")
    link_kb = html.escape(_rel(relpath, "menus.html"))
    link_map = html.escape(_rel(relpath, "sitemap.html"))
    link_home = html.escape(_rel(relpath, "index.html"))
    banner = (
        f'<style id="streak-archive-banner-style">{BANNER_CSS}</style>'
        f'<div id="streak-archive-banner" role="note">'
        f'<span class="tag">offline archive</span>'
        f'<span>{label}</span>'
        f'<a href="{link_home}">Home</a>'
        f'<a href="{link_kb}">Menus</a>'
        f'<a href="{link_map}">All pages</a>'
        f'<a href="{html.escape(original_url, quote=True)}" target="_blank" rel="noopener">Live original</a>'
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
        return _rel(relpath, target)

    return f"""<header><h1>{html.escape(title)}</h1>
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
            f'<div class="card"><h3><a href="{_rel("index.html", "pages/" + rec.relpath)}">'
            f'{html.escape(_page_label(rec))}</a></h3>'
            f'<div class="url">{html.escape(rec.url)}</div></div>'
        )
    sections_html = []
    for name, items in sections:
        links = "".join(
            f'<tr data-page data-search="{html.escape(((_page_label(r)) + " " + r.url).lower(), quote=True)}">'
            f'<td><a href="{_rel("index.html", "pages/" + r.relpath)}">{html.escape(_page_label(r))}</a></td>'
            f'<td><code>{html.escape(r.url)}</code></td><td>{r.status}</td></tr>'
            for r in items[:40]
        )
        sections_html.append(
            f'<h2>{html.escape(name)} <span class="pill">{len(items)}</span></h2>'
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
                    f'<details {"open" if depth < 1 else ""}><summary>{html.escape(key)}</summary>'
                    f'<div style="margin-left:14px">{inner}</div></details>'
                )
            else:
                rows.append(
                    f'<div data-page data-search="{html.escape((_page_label(value) + " " + value.url).lower(), quote=True)}">'
                    f'<a href="pages/{value.relpath}">{html.escape(_page_label(value))}</a> '
                    f'<span class="url sub">{html.escape(value.url)}</span></div>'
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
            search = html.escape((_page_label(rec) + " " + rec.url).lower(), quote=True)
            title = html.escape(rec.title or "—")
            url = html.escape(rec.url)
            open_link = f'<a href="pages/{rec.relpath}">open</a>' if rec.kind == "page" else ""
            status = html.escape(str(rec.status or rec.kind))
            note = html.escape(rec.error)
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
