"""Picks the right crawl engine for the machine it runs on."""

from __future__ import annotations

from .config import Config


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def make_engine(cfg: Config, log=print):
    choice = (cfg.engine or "auto").lower()
    if choice == "static":
        from .engine_static import StaticEngine

        return StaticEngine(cfg)
    if choice == "playwright":
        from .engine_playwright import PlaywrightEngine

        engine = PlaywrightEngine(cfg, log=log)
        engine.start()
        return engine
    if playwright_available():
        from .engine_playwright import PlaywrightEngine

        engine = PlaywrightEngine(cfg, log=log)
        engine.start()
        return engine
    from .engine_static import StaticEngine

    log("  note: Playwright is not installed, so JavaScript pages will render partially.")
    log("        For the full logged-in dashboard install it:")
    log("          pip install playwright && python -m playwright install chromium")
    return StaticEngine(cfg)
