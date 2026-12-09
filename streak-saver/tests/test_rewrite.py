import posixpath
import unittest

from streak_saver import htmlproc, urls as U


class FakeLinker:
    """Records what the rewriter asks for, without touching the network."""

    def __init__(self):
        self.assets, self.pages = [], []

    def asset(self, url, kind="asset"):
        self.assets.append(url)
        return U.asset_relpath(url)

    def page(self, url):
        self.pages.append(url)
        return "pages/" + U.page_relpath(url)

    def is_internal(self, url):
        return U.host_allowed(U.info(url).host, {"streak.tech", "*.streak.tech"})


class TreeTests(unittest.TestCase):
    def test_roundtrip_text_and_attrs(self):
        out = htmlproc.serialize(htmlproc.TreeBuilder().parse('<p class="a">a &amp; b</p>'))
        self.assertIn('class="a"', out)
        self.assertIn("a &amp; b", out)

    def test_implicit_close(self):
        out = htmlproc.serialize(htmlproc.TreeBuilder().parse("<ul><li>a<li>b</ul>"))
        self.assertEqual(out.count("</li>"), 2)

    def test_void_tags_not_closed(self):
        out = htmlproc.serialize(htmlproc.TreeBuilder().parse("<br><img src=x>"))
        self.assertNotIn("</br>", out)
        self.assertNotIn("</img>", out)

    def test_script_body_not_escaped(self):
        src = "<script>if (a < b && c > d) x();</script>"
        out = htmlproc.serialize(htmlproc.TreeBuilder().parse(src))
        self.assertIn("a < b && c > d", out)

    def test_broken_markup_survives(self):
        out = htmlproc.serialize(htmlproc.TreeBuilder().parse("<div><p>hi</div></span>"))
        self.assertIn("hi", out)


class RewriteTests(unittest.TestCase):
    def rewrite(self, doc, url="https://www.streak.tech/app/x"):
        linker = FakeLinker()
        text, stats, discovered = htmlproc.rewrite_document(
            doc, url, "pages/app/x.html", linker)
        return text, stats, discovered, linker

    def test_internal_links_become_relative_files(self):
        text, stats, discovered, _ = self.rewrite('<a href="/dashboard">d</a>')
        # from pages/app/x.html the dashboard lives one level up
        self.assertIn('href="../dashboard/index.html"', text)
        self.assertEqual(stats.links, 1)
        self.assertEqual(discovered, ["https://streak.tech/dashboard"])

    def test_same_page_link_becomes_self(self):
        text, _, _, _ = self.rewrite('<a href="/app/x">x</a>')
        # /app/x maps to pages/app/x/index.html, i.e. a sibling folder
        self.assertIn('href="x/index.html"', text)

    def test_external_links_kept_absolute(self):
        text, stats, _, _ = self.rewrite('<a href="https://other.com/a">o</a>')
        self.assertIn('href="https://other.com/a"', text)
        self.assertIn('target="_blank"', text)
        self.assertEqual(stats.links, 0)

    def test_assets_downloaded_and_rewritten(self):
        text, stats, _, linker = self.rewrite('<img src="/static/a.png">')
        self.assertEqual(len(linker.assets), 1)
        self.assertIn('src="../../assets/streak.tech/static/a.png"', text)

    def test_srcset(self):
        text, *_ = self.rewrite('<img srcset="/a.png 1x, /b.png 2x">')
        self.assertIn("a.png 1x", text)
        self.assertIn("b.png 2x", text)

    def test_forms_point_at_readonly_page(self):
        text, stats, *_ = self.rewrite('<form action="/api/x" method="post"></form>')
        self.assertIn('action="../../_forms.html"', text)
        self.assertNotIn("method=", text)
        self.assertEqual(stats.forms, 1)

    def test_inline_style_urls(self):
        text, *_ = self.rewrite('<div style="background:url(/bg.jpg)"></div>')
        self.assertIn("url('../../assets/streak.tech/bg.jpg')", text)

    def test_style_block_urls(self):
        text, *_ = self.rewrite("<style>.a{background:url(/bg.jpg)}</style>")
        self.assertIn("../../assets/streak.tech/bg.jpg", text)

    def test_base_href_is_honoured_and_removed(self):
        text, _, discovered, _ = self.rewrite('<base href="/deep/"><a href="page">p</a>')
        self.assertNotIn("<base", text)
        self.assertTrue(any("/deep/page" in url for url in discovered))

    def test_js_and_anchor_links_untouched(self):
        doc = '<a href="javascript:void(0)">j</a><a href="#top">t</a>'
        text, stats, *_ = self.rewrite(doc)
        self.assertIn("javascript:void(0)", text)
        self.assertIn('href="#top"', text)
        self.assertEqual(stats.links, 0)

    def test_iframes_are_saved_as_pages(self):
        text, stats, discovered, _ = self.rewrite('<iframe src="/embed/widget"></iframe>')
        self.assertIn('src="../embed/widget/index.html"', text)
        self.assertTrue(any("/embed/widget" in url for url in discovered))

    def test_charset_and_title_added(self):
        text, *_ = self.rewrite("<html><body>x</body></html>")
        self.assertIn('charset="utf-8"', text)
        self.assertIn("<title>", text)

    def test_download_links_are_saved_as_files(self):
        text, *_ = self.rewrite('<a href="/reports/export.csv">csv</a>')
        self.assertIn("assets/streak.tech/reports/export.csv", text)

    def test_existing_charset_kept(self):
        doc = '<html><head><meta charset="iso-8859-1"></head><body>x</body></html>'
        text, *_ = self.rewrite(doc)
        self.assertEqual(text.count("charset="), 1)


class CssTests(unittest.TestCase):
    def test_url_and_import(self):
        css, stats = htmlproc.rewrite_css(
            "@import url('/a.css');.b{background:url(../img/c.png)}",
            "https://streak.tech/css/main.css", FakeLinker(), "assets/streak.tech/css/main.css")
        self.assertIn("../a.css", css)
        self.assertIn("../img/c.png", css)
        self.assertEqual(stats.assets, 2)

    def test_data_uri_untouched(self):
        css, _ = htmlproc.rewrite_css(".a{background:url(data:image/png;base64,AAA)}",
                                      "https://streak.tech/a.css", FakeLinker(), "a.css")
        self.assertIn("data:image/png;base64,AAA", css)

    def test_extension_guess(self):
        self.assertEqual(htmlproc.guess_asset_extension("https://x/y.png", ""), ".png")
        self.assertEqual(htmlproc.guess_asset_extension("https://x/font", "font/woff2"), ".woff2")
        self.assertEqual(htmlproc.guess_asset_extension("https://x/thing", ""), ".bin")

    def test_rel_helpers(self):
        self.assertEqual(htmlproc._rel("pages/app/x.html", "pages/app/y.html"), "y.html")
        self.assertEqual(htmlproc._rel("pages/a/b/c.html", "index.html"), "../../../index.html")


if __name__ == "__main__":
    unittest.main()
