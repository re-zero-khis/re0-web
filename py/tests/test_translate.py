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
import onekey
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


    def test_crawler_proxy_is_separate_from_translation_proxy(self):
        for extra, expected in (
            ([], ("127.0.0.1", 0)),
            (["--translation-proxy-host", "translation.proxy.test", "--translation-proxy-port", "8443"],
             ("translation.proxy.test", 8443)),
        ):
            with self.subTest(translation_proxy=expected), TemporaryDirectory() as directory:
                with patch.object(sys, "argv", [
                    "onekey.py", "-a", "test-key",
                    "--proxy", "--host", "crawler.proxy.test", "--port", "3128",
                    *extra,
                ]):
                    args = onekey.args()
                path = Path(directory) / "chapter.md"
                path.write_text("# 『章』\n------\n静かだった。", encoding="utf-8")
                self.responses = ["标题", "四下一片寂静。"]
                with patch.object(chapters, "ChatgptTranslation", wraps=chapters.ChatgptTranslation) as client:
                    chapters.translate(args, path)
                self.assertEqual((args.host, args.port), ("crawler.proxy.test", 3128))
                self.assertEqual((client.call_args.kwargs["proxy_ip"], client.call_args.kwargs["proxy_port"]),
                                 expected)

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


    def test_incorrect_dictionary_terms_and_empty_paragraphs_are_retried(self):
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "terms.md"
            chapter.write_text(
                "# 『章』\n------\n「ムラク！」\n\n『巌』が姿を見せた。\n\n呪印が残っている。\n\n立ち上がった。",
                encoding="utf-8",
            )
            self.responses = [
                "标题",
                [{"id": 1, "translation": "「魔枪！」"}, {"id": 2, "translation": "『磐石』现身。"},
                 {"id": 3, "translation": "诅印还在。"}, {"id": 4, "translation": "   "}],
                [{"id": 1, "translation": "「木拉库！」"}],
                [{"id": 2, "translation": "『岩』现身。"}],
                [{"id": 3, "translation": "咒印还在。"}],
                [{"id": 4, "translation": "站了起来。"}],
            ]
            chapters.translate(self.args, chapter)
            result = chapter.read_text(encoding="utf-8")
        self.assertIn("「木拉库！」\n\n『岩』现身。\n\n咒印还在。\n\n站了起来。", result)
        self.assertEqual([json.loads(request["messages"][1]["content"])[0]["id"]
                          for request in self.requests[2:]], [1, 2, 3, 4])

    def test_full_names_do_not_match_inside_other_words(self):
        dictionary = WordTranslation()
        dictionary.load_dict()
        source = "ラインハルト、エミリアーゼ、エミリアたん・マジ・天使、エミリアたん"
        self.assertEqual(chapters.required_terms(source, dictionary), {
            "ラインハルト": "莱因哈鲁特",
            "エミリアーゼ": "艾米莉娅元素",
            "エミリアたん・マジ・天使": "Ｅ・Ｍ・Ｔ（艾米莉娅碳・真・天使）",
            "エミリアたん": "艾米莉娅碳",
        })

    def test_extra_e_is_retried_even_when_the_nickname_is_present(self):
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "letters.md"
            chapter.write_text(
                "# 『章』\n------\nエミリアたん、とエミリアたんに呼びかけた。\n\n「エミリアたん・マジ・天使！」",
                encoding="utf-8",
            )
            self.responses = [
                "标题",
                "「艾米莉娅碳」，他喊了Ｅ一声。\n\n「Ｅ・Ｍ・Ｔ（艾米莉娅碳・真・天使）！」",
                [{"id": 1, "translation": "他叫了一声「艾米莉娅碳」。"}],
            ]
            chapters.translate(self.args, chapter)
            result = chapter.read_text(encoding="utf-8")
        self.assertEqual(len(self.requests), 3)
        self.assertIn("他叫了一声「艾米莉娅碳」。", result)
        self.assertIn("Ｅ・Ｍ・Ｔ", result)

    def test_copied_text_with_distinct_ids_is_retried_but_source_repetition_is_kept(self):
        copied = "那片森林里的风从昨天夜里就没停过"
        first = "森を吹く風は昨日の夜から止まなかった。"
        refrain = "何があってもこの場所に帰ってくると約束した。"
        refrain_translation = "无论发生什么他都答应一定会回到这里"
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "copies.md"
            chapter.write_text("# 『章』\n------\n" + "\n\n".join(
                (first, "川辺には朝もやが立ちこめていた。", refrain, refrain)
            ), encoding="utf-8")
            self.responses = [
                "标题", "\n\n".join((copied + "。", copied + "！", refrain_translation, refrain_translation)),
                [{"id": 1, "translation": copied + "。"}],
                [{"id": 2, "translation": "河岸笼罩在晨雾里。"}],
            ]
            chapters.translate(self.args, chapter)
            result = chapter.read_text(encoding="utf-8")
        self.assertEqual(result.count(copied), 1)
        self.assertEqual(result.count(refrain_translation), 2)
        self.assertEqual(len(self.requests), 4)

    def test_cross_scene_copy_that_survives_retry_cannot_overwrite_the_file(self):
        copied = "那片森林里的风从昨天夜里就没停过。"
        first = "森を吹く風は昨日の夜から止まなかった。"
        second = "川辺には朝もやが立ちこめていた。"
        source = f"# 『章』\n------\n{first}\n\n{chapters.SEGMENT_SPLIT}\n\n{second}"
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "scenes.md"
            chapter.write_text(source, encoding="utf-8")
            self.responses = ["标题", copied, copied, copied]
            with patch.object(chapters, "split_body", return_value=[first, chapters.SEGMENT_SPLIT, second]):
                with self.assertRaisesRegex(TranslationResponseError, "重译后仍与其他原文段落重复"):
                    chapters.translate(self.args, chapter)
            self.assertEqual(chapter.read_text(encoding="utf-8"), source)
        self.assertEqual(len(self.requests), 4)

    def test_merged_paragraph_and_missing_dialogue_quotes_are_retried(self):
        with TemporaryDirectory() as directory:
            chapter = Path(directory) / "dialogue.md"
            chapter.write_text("# 『章』\n------\n「ムラク！」\n\n見上げた。", encoding="utf-8")
            self.responses = [
                "标题",
                [{"id": 1, "translation": "木拉库！"}, {"id": 2, "translation": "抬起了头。\n\n把别段也放进来。"}],
                [{"id": 1, "translation": "「木拉库！」"}],
                [{"id": 2, "translation": "抬起了头。"}],
            ]
            chapters.translate(self.args, chapter)
            result = chapter.read_text(encoding="utf-8")
        self.assertIn("「木拉库！」\n\n抬起了头。", result)
        self.assertEqual(len(self.requests), 4)

    def test_chapter_10_sections_41_to_50_pass_offline_replay(self):
        root = Path(__file__).resolve().parents[2] / "mdbook/src/markdown"
        dictionary = WordTranslation()
        dictionary.load_dict()
        with TemporaryDirectory() as directory:
            for number in range(41, 51):
                with self.subTest(section=number):
                    relative = f"chapter100/{number}.md"
                    source = root / "jp" / relative
                    approved = (root / "ch" / relative).read_text(encoding="utf-8")
                    title, content = chapters.split_article(approved)
                    approved_blocks = [line.strip() for line in chapters.PARAGRAPH_BREAK.split(content) if line.strip()]
                    translations = [block for block in approved_blocks if block.replace("※", "").strip()]
                    _, original = chapters.split_article(source.read_text(encoding="utf-8"))
                    _, expected_payload, source_blocks, _ = chapters.prepare_translation(original, dictionary)
                    self.assertEqual([i for i, block in enumerate(source_blocks) if block is None],
                                     [i for i, block in enumerate(approved_blocks) if not block.replace("※", "").strip()])
                    expected_sources = [paragraph["text"] for paragraph in json.loads(expected_payload)]
                    self.assertEqual(len(expected_sources), len(translations))
                    offset = 0

                    def replay(client, encoding, role, payload, output_tokens):
                        nonlocal offset
                        self.assertNotIn("这次只翻译给出的一个段落", role)
                        if output_tokens == chapters.TITLE_OUTPUT_TOKENS:
                            return [{"id": 1, "translation": title}]
                        requested = json.loads(payload)
                        end = offset + len(requested)
                        self.assertEqual([entry["text"] for entry in requested], expected_sources[offset:end])
                        result = [{"id": entry["id"], "translation": translation}
                                  for entry, translation in zip(requested, translations[offset:end])]
                        offset = end
                        return result

                    target = Path(directory) / f"{number}.md"
                    with patch.object(chapters, "request_paragraphs", side_effect=replay):
                        chapters.translate(self.args, target, source_path=source)
                    self.assertEqual(offset, len(translations))
                    actual_title, actual_body = chapters.split_article(target.read_text(encoding="utf-8"))
                    self.assertEqual(actual_title, title)
                    expected_body = chapters.DOUBLE_CRLF.join(
                        block if block.replace("※", "").strip() else chapters.SEGMENT_SPLIT
                        for block in approved_blocks
                    )
                    self.assertEqual(actual_body.strip(), chapters.convert(self.args, expected_body))
