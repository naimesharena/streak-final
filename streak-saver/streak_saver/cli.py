"""Command line entry point: ``streak-saver <command>``."""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

from . import __version__, report
from .config import DEFAULT_LOGIN_URL, DEFAULT_START_URLS, Config
from .urls import info as U_host
from .crawler import Saver
from .engine_static import StaticEngine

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
    parser.add_argument("--version", action="version", version=f"streak-saver {__version__}")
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
        host = (U_host(url).host or "").removeprefix("www.")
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
    from .engine import make_engine, playwright_available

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
    from .engine import make_engine, playwright_available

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
    print(f"  streak-saver      {__version__}")
    from .engine import playwright_available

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
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tests.mock_site import MockSite  # type: ignore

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
    from .crawler import PageRecord

    saver.pages = {}
    for item in data.get("pages", []):
        rec = PageRecord(url=item["url"], relpath=item["file"].removeprefix("pages/"),
                         title=item.get("title", ""), status=item.get("status", 200),
                         depth=item.get("depth", 0), kind=item.get("kind", "page"),
                         assets=item.get("assets", 0), error=item.get("error", ""))
        saver.pages[item["url"]] = rec
    meta = report.build_outputs(saver)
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
            index = (Path(out) / "index.html").resolve()
            if index.exists():
                import webbrowser

                webbrowser.open(index.as_uri())
                print(f"  opened {index}")
            else:
                print(f"  nothing downloaded yet at {index}")
        elif choice == "4":
            from .verify import print_report, verify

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
    from .verify import print_report, verify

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
