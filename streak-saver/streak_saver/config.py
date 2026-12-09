"""Run configuration."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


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
