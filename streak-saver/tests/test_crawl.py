"""End-to-end tests against a local fake site (no internet needed)."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from streak_saver.config import Config
from streak_saver.crawler import Saver
from streak_saver.engine_static import StaticEngine
from streak_saver.verify import verify
from tests.mock_site import MockSite


class CrawlEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = MockSite().__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.site.__exit__(None, None, None)

    def make_saver(self, out: Path, *, login=True, **overrides):
        cfg = Config()
        cfg.start_urls = [self.site.url + "/"]
        cfg.login_url = self.site.url + "/login"
        cfg.allowed_hosts = {"127.0.0.1"}
        cfg.out_dir = out
        cfg.engine = "static"
        cfg.delay = 0
        cfg.session_file = out / "session.json"
        for key, value in overrides.items():
            setattr(cfg, key, value)
        cfg.ensure_dirs()
        engine = StaticEngine(cfg)
        if login:
            engine.fetcher._add_cookies([{"name": "session", "value": "mock-ok",
                                          "domain": "127.0.0.1", "path": "/"}])
        saver = Saver(cfg, engine, log=lambda *_: None)
        return saver

    def test_logged_in_crawl_saves_every_menu_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            saver = self.make_saver(out)
            saver.run()
            meta = saver.finish()

            self.assertGreaterEqual(meta["pages"], 12)
            self.assertEqual(meta["blocked"], 0, "logged-in crawl must not hit login walls")
            saved = {r.url.replace(self.site.url, "") for r in saver.pages.values()}
            for path in ("/deals/pipeline", "/deals/board", "/deals/archive/2024",
                         "/reports?range=30d", "/app#/contacts/list", "/settings/profile"):
                self.assertTrue(any(path in url for url in saved), path)

            # the offline navigation layer exists
            for name in ("index.html", "menus.html", "sitemap.html", "search.html",
                         "_forms.html", "archive.json", "pages.json", "README.md"):
                self.assertTrue((out / name).exists(), name)

            # assets incl. css and its nested font
            self.assertTrue((out / "assets/127.0.0.1/static/app.css").exists())
            self.assertTrue((out / "assets/127.0.0.1/static/fonts/x.woff2").exists())

            # every local link resolves
            result = verify(out)
            self.assertEqual(result.missing, [], result.missing[:5])

            # saved page points at relative files, not the live site
            page = (out / "pages/deals/pipeline/index.html").read_text()
            self.assertIn("../../dashboard/index.html", page)
            self.assertIn("assets/127.0.0.1/static/app.css", page)
            self.assertIn("streak-archive-banner", page)
            self.assertNotIn('href="/deals/board"', page)

            data = json.loads((out / "archive.json").read_text())
            self.assertGreater(data["pages"], 10)

    def test_scripts_stripped_by_default_but_kept_with_keep_js(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            saver = self.make_saver(out)
            saver.run()
            page = (out / "pages/deals/board/index.html").read_text()
            self.assertNotIn("<script", page.split("streak-archive-banner")[0],
                             "site JS must be stripped so the captured content stays visible")
            self.assertTrue((out / "assets/127.0.0.1/static/app.js").exists())
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            saver = self.make_saver(out, drop_scripts=False)
            saver.run()
            page = (out / "pages/deals/board/index.html").read_text()
            self.assertIn("app.js", page)

    def test_resume_does_not_refetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            first = self.make_saver(out)
            first.run()
            first.finish()
            before = len(first.pages)
            requests = []
            second = self.make_saver(out)
            original = second.engine.fetch_page

            def counting(url, referer=None):
                requests.append(url)
                return original(url, referer)

            second.engine.fetch_page = counting
            second.run()
            second.finish()
            self.assertEqual(len(second.pages), before)
            self.assertEqual(requests, [], "resume must not re-download saved pages")

    def test_without_login_pages_are_marked_not_silently_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            saver = self.make_saver(out, login=False)
            saver.run()
            meta = saver.finish()
            self.assertGreater(meta["blocked"], 0)
            smap = (out / "sitemap.html").read_text()
            self.assertIn("Needed login", smap)
            self.assertIn("deals/pipeline", smap)
            blocked = json.loads((out / "archive.json").read_text())["blocked"]
            self.assertTrue(any("pipeline" in b["url"] for b in blocked))

    def test_never_crawls_logout_or_listed_in_robots(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            saver = self.make_saver(out)
            saver.run()
            urls = [r.url for r in saver.pages.values()]
            self.assertFalse(any("/logout" in u for u in urls))
            self.assertFalse(any("/private/" in u for u in urls))

    def test_limits_are_respected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            saver = self.make_saver(out, max_pages=3)
            saver.run()
            saver.finish()
            self.assertLessEqual(len(saver.pages), 3)

    def test_query_and_hash_variants_are_separate_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            saver = self.make_saver(out)
            saver.run()
            saver.finish()
            pages = sorted(p.name for p in (out / "pages/reports").glob("*.html"))
            self.assertEqual(len(pages), 2)
            hashes = sorted(p.name for p in (out / "pages/app").glob("*.html"))
            self.assertEqual(len(hashes), 2)

    def test_rerun_after_deleting_outputs_still_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            saver = self.make_saver(out)
            saver.run()
            shutil.rmtree(out / "pages")
            (out / "pages").mkdir()
            meta = saver.finish()
            self.assertGreater(meta["pages"], 0)


if __name__ == "__main__":
    unittest.main()
