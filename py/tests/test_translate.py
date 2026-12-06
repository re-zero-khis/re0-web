import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from openai import OpenAI
from transgpt.trans_chatgpt import TranslationResponseError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import translate as chapters
from common.trans import WordTranslation


class TestChapterTranslation(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.responses = []
        http_client = httpx.Client(transport=httpx.MockTransport(self.respond))
        self.addCleanup(http_client.close)
        patchers = (
            patch.dict(os.environ, {
                "OPENAI_BASE_URL": "https://translation.example.test/v1",
                "PY_TRANSGPT_MODEL": "",
            }),
            patch("transgpt.trans_chatgpt.OpenAI", side_effect=lambda api_key, **kwargs: OpenAI(
                api_key=api_key, http_client=http_client,
            )),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.args = SimpleNamespace(gpt_key="test-key", host="127.0.0.1", port=0)

    def respond(self, request):
        self.requests.append(json.loads(request.content))
        translated = self.responses.pop(0)
        if isinstance(translated, str):
            translated = [
                {"id": number, "translation": paragraph}
                for number, paragraph in enumerate(translated.split("\n\n"), 1)
            ]
        return httpx.Response(200, json={
            "id": "test",
            "object": "chat.completion",
            "created": 1,
            "model": self.requests[-1]["model"],
            "choices": [{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps({"paragraphs": translated})},
            }],
        })

    def test_dictionary_preserves_explicit_names_and_full_abbreviation(self):
        dictionary = WordTranslation()
        dictionary.load_dict()
        self.assertEqual(dictionary.translate("エミリアたん、エミリア、Ｅ、イリア。"), "艾米莉娅碳、艾米莉娅、Ｅ、イリア。")
        self.assertEqual(
            dictionary.translate("エミリアたん・マジ・天使"),
            "Ｅ・Ｍ・Ｔ（艾米莉娅碳・真・天使）",
        )

    def test_short_chapter_keeps_markers_and_translates_in_one_body_request(self):
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "chapter.md"
            chapter.write_text(
                "# 『エミリアたん』\n------\nエミリアたんはＥと書いた。\n"
                + chapters.SEGMENT_SPLIT + "\n------\n\nエミリアは振り向いた。",
                encoding="utf-8",
            )
            self.responses = [
                "⟦RE0_EMILIA_TAN⟧",
                "⟦RE0_EMILIA_TAN⟧写下了Ｅ。\n\n------\n\n⟦RE0_EMILIA⟧回过头。",
            ]
            chapters.translate(self.args, chapter)
            updated = chapter.read_text(encoding="utf-8")

        self.assertEqual(len(self.requests), 2)
        title, body = self.requests
        self.assertEqual(title["model"], "gpt-6-luna")
        self.assertEqual(title["max_completion_tokens"], chapters.TITLE_OUTPUT_TOKENS)
        self.assertEqual(body["max_completion_tokens"], chapters.BODY_OUTPUT_TOKENS)
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        self.assertIn("艾米莉娅碳", body["messages"][0]["content"])
        self.assertIn("------", [p["text"] for p in json.loads(body["messages"][1]["content"])])
        self.assertNotIn("△▼", body["messages"][1]["content"])
        self.assertNotIn("RE0_SCENE", body["messages"][0]["content"])
        self.assertIn("# 『艾米莉娅碳』", updated)
        self.assertIn("艾米莉娅碳写下了Ｅ。", updated)
        self.assertIn("艾米莉娅回过头。", updated)
        self.assertEqual(updated.count("※"), 23)

    def test_long_chapter_splits_at_scene_change_and_carries_reference(self):
        first = "第一場。\n\n" + ("彼女はもう一度振り向いた。\n\n" * 550)
        second = "第二場。\n\n" + ("その声が遠くから聞こえた。\n\n" * 550)
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "long.md"
            chapter.write_text("# 『場面』\n------\n" + first + chapters.SEGMENT_SPLIT + "\n\n" + second,
                               encoding="utf-8")
            self.responses = [
                "场景",
                "第一场译文。\n\n" + "\n\n".join(f"第一场第 {i} 段。" for i in range(1, 551)),
                "第二场译文。\n\n" + "\n\n".join(f"第二场第 {i} 段。" for i in range(1, 551)),
            ]
            chapters.translate(self.args, chapter)
            updated = chapter.read_text(encoding="utf-8")

        self.assertEqual(len(self.requests), 3)
        first_request, second_request = self.requests[1:]
        self.assertIn("第一場", first_request["messages"][1]["content"])
        self.assertNotIn("第二場", first_request["messages"][1]["content"])
        self.assertIn("第二場", second_request["messages"][1]["content"])
        self.assertNotIn("第一場", second_request["messages"][1]["content"])
        self.assertIn("第一场第 550 段。", second_request["messages"][0]["content"])
        self.assertNotIn("第一场译文。", second_request["messages"][1]["content"])
        self.assertEqual(updated.count("※"), 23)
        self.assertLess(updated.index("第一场译文。"), updated.index("※"))
        self.assertLess(updated.index("※"), updated.index("第二场译文。"))
        encoding = chapters.tiktoken.get_encoding("o200k_base")
        for request in self.requests[1:]:
            input_tokens = sum(len(encoding.encode_ordinary(msg["content"])) for msg in request["messages"])
            self.assertLessEqual(input_tokens + request["max_completion_tokens"]
                                 + chapters.REQUEST_OVERHEAD_TOKENS, chapters.TOTAL_TOKEN_BUDGET)

    def test_oversized_scene_falls_back_to_paragraphs_and_unicode_safe_text(self):
        content = "あ" * 20 + "。\n\n" + "い" * 80 + "。\n\n" + "う" * 20 + "。"
        fits = lambda source: len(source) <= 40
        chunks = chapters.split_body(content, fits, fits)
        self.assertGreater(len(chunks), 2)
        self.assertTrue(all(fits(chunk) for chunk in chunks))
        self.assertEqual("".join(chunks), content)
        self.assertTrue(chunks[0].endswith("。\n\n"))

    def test_missing_protected_name_does_not_overwrite_chapter(self):
        source = "# 『章』\n------\nエミリアたんは振り向いた。"
        self.responses = ["标题", "Ｅ回头了。", "艾米莉娅回头了。"]
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "original.md"
            chapter.write_text(source, encoding="utf-8")
            with self.assertRaisesRegex(TranslationResponseError, "RE0_EMILIA_TAN"):
                chapters.translate(self.args, chapter)
            self.assertEqual(chapter.read_text(encoding="utf-8"), source)

    def test_accepts_correct_spelling_and_retries_only_the_incorrect_paragraph(self):
        source = "# 『章』\n------\nエミリアは書いた。\n\nエミリアたんは振り向いた。"
        self.responses = [
            "标题", "艾米莉娅写下了。\n\nＥ回头了。",
            [{"id": 2, "translation": "艾米莉娅碳回头了。"}],
        ]
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "original.md"
            chapter.write_text(source, encoding="utf-8")
            chapters.translate(self.args, chapter)
            translated = chapter.read_text(encoding="utf-8")
        self.assertIn("艾米莉娅写下了。", translated)
        self.assertIn("艾米莉娅碳回头了。", translated)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(json.loads(self.requests[-1]["messages"][1]["content"]), [
            {"id": 2, "text": "艾米莉娅碳は振り向いた。"},
        ])

    def test_preserves_a_literal_quoted_e_alongside_the_nickname(self):
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "letters.md"
            chapter.write_text("# 『手紙』\n------\nエミリアたんは『Ｅ』と書いた。", encoding="utf-8")
            self.responses = ["信", "⟦RE0_EMILIA_TAN⟧写下了『⟦RE0_WIDE_E⟧』。"]
            chapters.translate(self.args, chapter)
            self.assertIn("艾米莉娅碳写下了『Ｅ』。", chapter.read_text(encoding="utf-8"))

    def test_missing_or_repeated_paragraph_ids_are_repaired_in_source_order(self):
        source = "# 『章』\n------\n文一。\n\n文二。\n\n文三。"
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "original.md"
            chapter.write_text(source, encoding="utf-8")
            self.responses = [
                "标题",
                [{"id": 2, "translation": "重复"}, {"id": 1, "translation": "译文一。"},
                 {"id": 2, "translation": "重复"}],
                [{"id": 2, "translation": "译文二。"}],
                [{"id": 3, "translation": "译文三。"}],
            ]
            chapters.translate(self.args, chapter)
            self.assertIn("译文一。\n\n译文二。\n\n译文三。", chapter.read_text(encoding="utf-8"))
            self.assertEqual(len(self.requests), 4)

    def test_repeated_name_can_be_referred_to_naturally_within_one_paragraph(self):
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "repeat.md"
            chapter.write_text("# 『章』\n------\nエミリアを呼んだら、エミリアは振り向いた。", encoding="utf-8")
            self.responses = ["标题", "听见有人叫艾米莉娅，她回头了。"]
            chapters.translate(self.args, chapter)
            self.assertIn("听见有人叫艾米莉娅，她回头了。", chapter.read_text(encoding="utf-8"))
            self.assertEqual(len(self.requests), 2)

    def test_separate_source_does_not_overwrite_existing_translation_on_failure(self):
        source = "# 『章』\n------\nエミリアたんは振り向いた。"
        with TemporaryDirectory() as directory:
            original = Path(directory) / "original.md"
            target = Path(directory) / "translated.md"
            original.write_text(source, encoding="utf-8")
            target.write_text("已有译文", encoding="utf-8")
            self.responses = ["标题", "Ｅ回头了。", "Ｅ回头了。"]
            with self.assertRaises(TranslationResponseError):
                chapters.translate(self.args, target, source_path=original)
            self.assertEqual(target.read_text(encoding="utf-8"), "已有译文")
            self.assertEqual(original.read_text(encoding="utf-8"), source)
