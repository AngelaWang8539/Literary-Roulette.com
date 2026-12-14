"""The site is Folio Wanderer. These tests keep it that way: no old name creeps back, no patch leftovers get committed, the README lists exactly the
settings the code reads, and the thanks to Project Gutenberg stay where readers and maintainers will see them."""
import os
import re
import struct
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import fetchguard
import runtime
from tests.test_reliability import ReliabilityBase

ROOT = Path(__file__).resolve().parent.parent
TEXT = (".py", ".js", ".mjs", ".html", ".css", ".md", ".json", ".yml", ".yaml", ".sh", ".txt")
OLD_NAME = re.compile(r"roulette|literoulette|\bLR_|X-LR-|\blr[_:-]", re.I)


def tracked():
    """The files that ship: what git tracks. (None when git is not available, e.g. a plain zip of the folder.)"""
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return [Path(line) for line in out.splitlines() if (ROOT / line).is_file()]


class BrandTests(ReliabilityBase):
    def fetch(self, path):
        with self.client.get(path) as res:                     # closing the response also closes the static file behind it
            return res.status_code, res.get_data()

    def page(self, path):
        status, body = self.fetch(path)
        self.assertEqual(status, 200)
        return body.decode("utf-8")

    def test_pages_carry_the_new_name_and_not_the_old_one(self):
        for path, title in (("/", "Folio Wanderer"), ("/about", "About - Folio Wanderer")):
            with self.subTest(path=path):
                html = self.page(path)
                self.assertIn(f"<title>{title}</title>", html)
                self.assertIn("<span>Folio Wanderer</span>", html)
                self.assertIsNone(OLD_NAME.search(html), OLD_NAME.search(html) and html[OLD_NAME.search(html).start() - 40:OLD_NAME.search(html).end() + 40])

    def test_the_icons_and_the_share_image_the_page_points_at_really_exist(self):
        html = self.page("/")
        urls = re.findall(r'<link rel="(?:icon|apple-touch-icon)"[^>]*href="([^"]+)"', html)
        self.assertEqual(len(urls), 3)
        share = re.search(r'<meta property="og:image" content="https?://[^/]+(/static/[^"]+)"', html)
        self.assertTrue(share, "the share-preview image must be an absolute address")
        for url in urls + [share.group(1)]:
            status, body = self.fetch(url)
            self.assertEqual(status, 200, url)
            self.assertGreater(len(body), 500, url)
        mark = re.search(r'url\("(img/folio-wanderer-mark\.png)"\)', self.page("/static/style.css"))
        self.assertTrue(mark)
        status, body = self.fetch("/static/" + mark.group(1))
        self.assertEqual((status, body[:8]), (200, b"\x89PNG\r\n\x1a\n"))

    def test_the_mark_is_a_transparent_png_and_the_icons_have_the_right_sizes(self):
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
        self.assertEqual((reserved, kind, sorted((ico[6 + 16 * i] or 256) for i in range(count))), (0, 1, [16, 32, 48]))

    def test_the_translation_keys_still_match_the_page_text(self):
        i18n = (ROOT / "static/js/i18n.js").read_text(encoding="utf-8")
        index = (ROOT / "templates/index.html").read_text(encoding="utf-8")
        english = "Folio Wanderer does not try to remove DRM. Only upload books you are entitled to use."
        self.assertIn(english, i18n)
        self.assertIn(english, index)                       # the key and the page say exactly the same thing, or the translation is lost
        self.assertIn('["Support Project Gutenberg", "支持古腾堡计划", "Soutenir le Projet Gutenberg"]', i18n)

    def test_the_thanks_to_project_gutenberg_are_on_every_page_a_reader_can_reach(self):
        for path in ("/", "/about"):
            self.assertIn('href="https://www.gutenberg.org/donate/"', self.page(path), path)           # the footer link
        about = self.page("/about")
        for needle in ("Thanks to Project Gutenberg", "not affiliated with or endorsed by Project Gutenberg", "public domain in the United States", "registered trademark"):
            self.assertIn(needle, about)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for needle in ("https://www.gutenberg.org/donate/", "non-commercial", "not affiliated with or endorsed by Project Gutenberg", "NOTICE.md"):
            self.assertIn(needle, readme)
        self.assertTrue((ROOT / "NOTICE.md").is_file())

    def test_the_site_is_off_by_default_for_uncleared_rights_and_introduces_itself_under_its_new_name(self):
        self.assertFalse(self.app.config["ALLOW_PENDING_RIGHTS"])
        self.assertTrue(fetchguard.user_agent().startswith(f"FolioWanderer/{fetchguard.VERSION}"))
        self.assertEqual(fetchguard.VERSION.count("."), 1)


class NamesAndLeftoversTests(unittest.TestCase):
    def setUp(self):
        self.files = tracked()
        if self.files is None:
            self.skipTest("git is not available here")

    def test_the_old_name_is_nowhere_in_what_ships(self):
        # Only these exact phrases may stay, each for a reason: the old history-export marker (so backups still import) and the code and docs that
        # warn about old LR_ settings. The changelog is history and may name the old things.
        allowed = {"static/js/storage.js": ["literary-roulette"], "tests/js/storage_tests.mjs": ["literary-roulette"],
                   "runtime.py": ["LR_"], "tools/preflight.py": ["LR_"], "README.md": ["LR_"]}
        found = []
        for rel in self.files:
            if rel.suffix not in TEXT or rel.parts[0] in ("data", "node_modules") or str(rel) in ("CHANGELOG.md", "tests/test_brand.py"):
                continue
            for number, line in enumerate((ROOT / rel).read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                for phrase in allowed.get(str(rel), ()):
                    line = line.replace(phrase, "")
                if OLD_NAME.search(line):
                    found.append(f"{rel}:{number}: {line.strip()[:90]}")
        self.assertEqual(found, [])

    def test_no_patch_or_backup_files_are_committed(self):
        junk = [str(f) for f in self.files if re.search(r"\.(bak|orig|rej|patch|zip)$|\.pre-|\.before-|^LR-patch", f.name) or f.parts[0].startswith("LR-patch")]
        self.assertEqual(junk, [])

    def test_the_readme_lists_exactly_the_settings_the_code_reads(self):
        pattern = re.compile(r"\bFW_[A-Z0-9_]*[A-Z0-9]")
        code = set()
        for rel in self.files:
            if rel.suffix == ".py" and rel.parts[0] != "tests":
                code |= set(pattern.findall((ROOT / rel).read_text(encoding="utf-8")))
        documented = set(pattern.findall((ROOT / "README.md").read_text(encoding="utf-8")))
        self.assertEqual(sorted(code - documented), [], "read by the code but missing from the README table")
        self.assertEqual(sorted(documented - code), [], "in the README but not read by the code")
        for doc in (ROOT / "docs").glob("*.md"):
            stale = set(pattern.findall(doc.read_text(encoding="utf-8"))) - code
            self.assertEqual(sorted(stale), [], f"{doc.name} mentions settings that do not exist")

    def test_an_old_lr_setting_is_reported_not_silently_ignored(self):
        with self.assertLogs(level="WARNING") as logs:
            old = runtime.warn_about_old_variables({"LR_SECRET_KEY": "x", "LR_PRODUCTION": "1", "FW_PRODUCTION": "1", "PATH": "/bin"})
        self.assertEqual(old, ["LR_PRODUCTION", "LR_SECRET_KEY"])
        self.assertIn("LR_PRODUCTION, LR_SECRET_KEY", logs.output[0])
        self.assertEqual(runtime.warn_about_old_variables({"FW_PRODUCTION": "1"}), [])


if __name__ == "__main__":
    unittest.main()
