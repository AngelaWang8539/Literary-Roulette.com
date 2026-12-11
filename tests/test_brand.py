"""The site is called Folio Wanderer. Only what readers SEE was renamed: the browser's saved-history database, the exported-file marker, the
logger names and the environment variables keep their old names, because renaming those would orphan data or configuration."""
import re
import unittest
from pathlib import Path

from tests.test_reliability import ReliabilityBase

ROOT = Path(__file__).resolve().parent.parent
OLD = re.compile(r"literary[ _-]?roulette|literoulette", re.I)


class BrandTests(ReliabilityBase):
    def page(self, path):
        res = self.client.get(path)
        self.assertEqual(res.status_code, 200)
        return res.get_data(as_text=True)

    def test_pages_carry_the_new_name_and_not_the_old_one(self):
        for path, title in (("/", "Folio Wanderer"), ("/about", "About - Folio Wanderer")):
            with self.subTest(path=path):
                html = self.page(path)
                self.assertIn(f"<title>{title}</title>", html)
                self.assertIn("<span>Folio Wanderer</span>", html)
                self.assertIsNone(OLD.search(html), OLD.search(html) and html[OLD.search(html).start() - 40:OLD.search(html).end() + 40])

    def test_the_icons_the_page_points_at_really_exist(self):
        html = self.page("/")
        urls = re.findall(r'<link rel="(?:icon|apple-touch-icon)"[^>]*href="([^"]+)"', html)
        self.assertEqual(len(urls), 3)
        for url in urls:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, url)
            self.assertGreater(len(res.data), 500, url)
        css = self.client.get("/static/style.css").get_data(as_text=True)
        mark = re.search(r'url\("(img/folio-wanderer-mark\.png)"\)', css)
        self.assertTrue(mark)
        png = self.client.get("/static/" + mark.group(1))
        self.assertEqual((png.status_code, png.data[:8]), (200, b"\x89PNG\r\n\x1a\n"))

    def test_the_mark_is_a_transparent_png_and_the_icons_have_the_right_sizes(self):
        import struct

        def png(path):                                          # width, height and colour type straight from the PNG header (no imaging library needed)
            head = (ROOT / path).read_bytes()[:26]
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n", path)
            return struct.unpack(">II", head[16:24]), head[25]
        size, colour_type = png("static/img/folio-wanderer-mark.png")
        self.assertEqual((size[0], size[0] == size[1], colour_type), (256, True, 6))            # colour type 6 = RGBA: the paper is see-through
        for name, side in (("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512), ("favicon-32.png", 32)):
            self.assertEqual(png("static/img/" + name)[0], (side, side), name)
        ico = (ROOT / "static/favicon.ico").read_bytes()
        reserved, kind, count = struct.unpack("<HHH", ico[:6])
        sizes = sorted((ico[6 + 16 * i] or 256) for i in range(count))
        self.assertEqual((reserved, kind, sizes), (0, 1, [16, 32, 48]))

    def test_the_translation_keys_still_match_the_page_text(self):
        i18n = (ROOT / "static/js/i18n.js").read_text(encoding="utf-8")
        index = (ROOT / "templates/index.html").read_text(encoding="utf-8")
        english = "Folio Wanderer does not try to remove DRM. Only upload books you are entitled to use."
        self.assertIn(english, i18n)
        self.assertIn(english, index)                       # the key and the page say exactly the same thing, or the translation is lost
        self.assertIn("Folio Wanderer 也不会尝试破除 DRM", i18n)
        self.assertIn("Folio Wanderer n’essaie pas de supprimer les DRM", i18n)

    def test_nothing_a_reader_sees_still_says_the_old_name_and_the_legacy_keys_are_untouched(self):
        for folder in ("templates", "static/js", "static"):
            for path in (ROOT / folder).glob("*.html" if folder == "templates" else ("*.js" if folder.endswith("js") else "*.css")):
                text = path.read_text(encoding="utf-8")
                for line in text.splitlines():
                    if OLD.search(line):
                        self.assertIn("literary-roulette", line, f"{path.name}: {line.strip()[:90]}")      # only the legacy storage keys may remain
                        self.assertTrue(path.name == "storage.js", f"{path.name}: {line.strip()[:90]}")
        storage = (ROOT / "static/js/storage.js").read_text(encoding="utf-8")
        self.assertIn('const DB_NAME = "literary-roulette"', storage)               # renaming this would erase every visitor's saved history
        self.assertIn('app: "literary-roulette"', storage)                          # ... and make old exported files unimportable


if __name__ == "__main__":
    unittest.main()
