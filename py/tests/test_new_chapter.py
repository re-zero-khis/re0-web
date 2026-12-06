from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crawler
import index
import onekey


class TestNewChapter(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.markdown = self.root / "src/markdown"
        self.summary = self.root / "src/SUMMARY.md"
        self.summary.parent.mkdir()
        self.progress = self.root / "progress.bar"
        self.progress.write_text("799", encoding="utf-8")
        self.args = SimpleNamespace(proxy=False, port=0)
        patchers = (
            patch.multiple(crawler, DOWNLOAD_DIR=str(self.root / "downloads"),
                           PROGRESS_FILE=str(self.progress)),
            patch("crawler.time.sleep"),
            patch("onekey.MD_DIR", str(self.markdown)),
            patch("index.SUMMARY_PATH", str(self.summary)),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def episode_link(episode, title):
        return f'<a href="/n2267be/{episode}/" class="p-eplist__subtitle">{title}</a>'

    def mock_website(self, args, url, page=0):
        if url == crawler.HOME_URL:
            if page == 0:
                return '<a href="/n2267be/?p=9">最後へ</a>' + self.episode_link(1, "第一章１　『旧』")
            if page == 9:
                return self.episode_link(801, "第十一章１　『新章』")
            if page == 8:
                return (
                    self.episode_link(799, "第十章４９　『过去』")
                    + self.episode_link(800, "第十章５０　『雛』")
                )
            raise AssertionError(f"unexpected page {page}")
        return '<p id="L1">本文</p>'

    @staticmethod
    def mock_translate(args, target_path, source_path=None):
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(Path(source_path).read_text(encoding="utf-8") + "\n测试译文。\n", encoding="utf-8")

    def test_latest_pages_build_new_chapter_readmes_and_sidebar(self):
        self.summary.write_text(
            "# Summary\n\n# 汉化版\n\n"
            "* [第十章](markdown/ch/chapter100/README.md)\n"
            "\t* [49](markdown/ch/chapter100/49.md)\n"
            "* [ReZeroEX](markdown/ch/chapter999/README.md)\n",
            encoding="utf-8",
        )
        with patch("crawler.http_request", side_effect=self.mock_website), \
             patch("onekey.translate", side_effect=self.mock_translate):
            paths = crawler.crawler(self.args, on_download=lambda path: onekey.update_chapter(self.args, path))
            self.assertEqual([Path(path).parent.name for path in paths], ["第十章", "第十一章"])
            onekey.update_chapter(self.args, paths[-1])

        self.assertEqual(self.progress.read_text(encoding="utf-8"), "801")
        for lang in ("jp", "ch"):
            new_dir = self.markdown / lang / "chapter110"
            self.assertTrue((new_dir / "01.md").exists())
            readme = (new_dir / "README.md").read_text(encoding="utf-8")
            self.assertIn("## 第十一章", readme)
            self.assertEqual(readme.count("](01.md)"), 1)
        summary = self.summary.read_text(encoding="utf-8")
        self.assertIn("chapter100/50.md)\n* [第十一章]", summary)
        self.assertIn("chapter110/README.md)\n\t* [01", summary)
        self.assertLess(summary.index("chapter110/01.md"), summary.index("chapter999/README.md"))
        self.assertEqual(summary.count("chapter110/01.md"), 1)
        self.assertNotIn("markdown/jp/chapter110", summary)

    def test_failed_update_does_not_advance_download_progress(self):
        self.progress.write_text("800", encoding="utf-8")
        with patch("crawler.http_request", side_effect=self.mock_website), \
             self.assertRaisesRegex(RuntimeError, "index failed"):
            def fail(_):
                raise RuntimeError("index failed")
            crawler.crawler(self.args, on_download=fail)
        self.assertEqual(self.progress.read_text(encoding="utf-8"), "800")
        self.assertTrue((self.root / "downloads/第十一章/01.md").exists())

    def test_future_chapter_numbers_use_the_same_directory_rule(self):
        for name, expected in (("第十四章", "chapter140"), ("第二十章幕間", "chapter200"), ("第２１章", "chapter210")):
            with self.subTest(name=name):
                path = onekey.find_snk_path(self.root / name / "01.md", "ch")
                self.assertEqual(Path(path).parent.name, expected)
        self.assertIsNone(onekey.find_snk_path(self.root / "外伝" / "01.md", "ch"))
