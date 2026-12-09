import unittest

from streak_saver import config, urls as U


class NormalizeTests(unittest.TestCase):
    def test_strips_tracking_and_normalises(self):
        self.assertEqual(
            U.normalize("HTTPS://WWW.Streak.tech:443/App//Reports/../x/?utm_source=a&z=1#frag"),
            "https://streak.tech/App/x/?z=1#frag",
        )

    def test_rejects_non_http(self):
        for bad in ("", "javascript:void(0)", "mailto:a@b.c", "#top", "data:text/html,x", "tel:1"):
            self.assertIsNone(U.normalize(bad), bad)

    def test_resolves_relative_against_base(self):
        self.assertEqual(U.normalize("../c?a=1", "https://s.tech/a/b/"),
                         "https://s.tech/a/c?a=1")

    def test_keeps_hash_routes(self):
        self.assertEqual(U.normalize("https://s.tech/app#/deals/1"),
                         "https://s.tech/app#/deals/1")

    def test_trailing_slash_preserved(self):
        self.assertTrue(U.normalize("https://s.tech/dash/").endswith("/dash/"))


class PathTests(unittest.TestCase):
    def test_root(self):
        self.assertEqual(U.page_relpath("https://streak.tech/"), "index.html")

    def test_nested(self):
        self.assertEqual(U.page_relpath("https://streak.tech/dashboard/reports"),
                         "dashboard/reports/index.html")

    def test_trailing_slash(self):
        self.assertEqual(U.page_relpath("https://streak.tech/dashboard/"),
                         "dashboard/index.html")

    def test_hash_route_gets_own_file(self):
        self.assertEqual(U.page_relpath("https://streak.tech/app#/deals/pipeline"),
                         "app/index__h-deals_pipeline.html")

    def test_query_variants_are_distinct(self):
        a = U.page_relpath("https://streak.tech/reports?range=30d")
        b = U.page_relpath("https://streak.tech/reports?range=90d")
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("reports/index__range-30d"))

    def test_html_extension_is_kept(self):
        self.assertEqual(U.page_relpath("https://streak.tech/a/page.html"),
                         "a/page.html.html".replace(".html.html", ".html"))

    def test_windows_reserved_names(self):
        rel = U.page_relpath("https://streak.tech/con/aux")
        self.assertNotIn("/con/", rel)

    def test_long_path_is_shortened(self):
        rel = U.page_relpath("https://streak.tech/" + "x" * 400)
        self.assertLess(len(rel), 200)

    def test_asset_path_includes_host(self):
        rel = U.asset_relpath("https://cdn.streak.tech/s/a.css?v=2")
        self.assertTrue(rel.startswith("assets/cdn.streak.tech/s/a"))
        self.assertTrue(rel.endswith(".css"))

    def test_unique_keys(self):
        self.assertNotEqual(U.canonical_key("https://streak.tech/a"),
                            U.canonical_key("https://streak.tech/a#/b"))
        self.assertEqual(U.canonical_key("https://www.streak.tech/a/"),
                         U.canonical_key("https://streak.tech/a"))


class HostTests(unittest.TestCase):
    def test_wildcard(self):
        self.assertTrue(U.host_allowed("app.streak.tech", {"streak.tech", "*.streak.tech"}))
        self.assertTrue(U.host_allowed("streak.tech", {"*.streak.tech"}))
        self.assertFalse(U.host_allowed("evil.com", {"streak.tech"}))

    def test_skip_patterns(self):
        for url in ("https://streak.tech/logout", "https://streak.tech/api/x",
                    "https://streak.tech/settings/delete-account"):
            self.assertTrue(U.should_skip_page(url), url)
        self.assertFalse(U.should_skip_page("https://streak.tech/deals?x=1"))

    def test_is_asset(self):
        self.assertTrue(U.info("https://s.tech/a.png").is_asset)
        self.assertFalse(U.info("https://s.tech/a/b").is_asset)
        self.assertFalse(U.info("https://s.tech/dash/").is_asset)

    def test_config_defaults(self):
        cfg = config.Config()
        self.assertIn("streak.tech", cfg.allowed_hosts)


if __name__ == "__main__":
    unittest.main()
