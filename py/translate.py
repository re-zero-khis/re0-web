#!/usr/bin/env python
# -*- coding: utf-8 -*-
# --------------------------------------------
# 自动机翻指定的 *.md 文件
# --------------------------------------------

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from unicodedata import normalize

import tiktoken

from common.utils import split_article
from common.trans import KATAKANA, WordTranslation
from format import format_dir, format_file
from transgpt.trans_chatgpt import (
    ARG_MAX_COMPLETION_TOKENS,
    ARG_REASONING_EFFORT,
    ARG_ROLE,
    CHATGPT_6_LUNA,
    ChatgptTranslation,
    TranslationResponseError,
)
from common.settings import CHARSET, DATA_SPLIT, DOUBLE_CRLF, SEGMENT_SPLIT
from color_log.clog import log


def args() :
    parser = argparse.ArgumentParser(
        prog='', # 会被 usage 覆盖
        usage='python ./py/translate.py -i {api_id} -k {api_pass} -g {gpt_key} -t {want to translate filepath}',  
        description='对某个日语文件进行机翻',  
        epilog='更多参数可用 python ./py/onekey.py -h 查看'
    )
    parser.add_argument('-i', '--api_id', dest='api_id', type=str, default="", help='腾讯翻译 API ID')
    parser.add_argument('-k', '--api_key', dest='api_key', type=str, default="", help='腾讯翻译 API KEY')
    parser.add_argument('-g', '--gpt_key', dest='gpt_key', type=str, default="", help='ChatGPT KEY')
    parser.add_argument('-t', '--trans_path', dest='trans_path', type=str, default="", help='待翻译的文件路径')
    parser.add_argument('-d', '--trans_dir', dest='trans_dir', type=str, default="", help='待翻译的目录路径')
    parser.add_argument('-s', '--host', dest='translation_proxy_host', type=str, default="127.0.0.1", help='翻译 API 的 HTTP 代理地址')
    parser.add_argument('-p', '--port', dest='translation_proxy_port', type=int, default=0, help='翻译 API 的 HTTP 代理端口（默认直连）')
    return parser.parse_args()
    


def main(args) :
    # 翻译单个文件
    if args.trans_path:
        translate(args, args.trans_path)
        format_file(args.trans_path)

    # 翻译目录
    elif args.trans_dir:
        trans_dir(args, args.trans_dir)
        format_dir(args.trans_dir)



def trans_dir(args, dirpath) :
    for root, dirs, names in os.walk(dirpath):
        for name in names:
            if not name.endswith(".md") :
                continue
            
            if name == "README.md":
                continue

            filepath = os.path.join(root, name)
            translate(args, filepath)


TOTAL_TOKEN_BUDGET = 32 * 1024
BODY_OUTPUT_TOKENS = 16 * 1024
TITLE_OUTPUT_TOKENS = 512
REFERENCE_TOKENS = 1024
REFERENCE_HEADER = "\n上文译文（仅供参考）\n"
# 预留消息封装、JSON Schema 和本地分词估算的余量。
REQUEST_OVERHEAD_TOKENS = 512

TRANSLATION_SCHEMA = {
    "type": "object",
    "properties": {
        "paragraphs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "translation": {"type": "string"}},
                "required": ["id", "translation"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["paragraphs"],
    "additionalProperties": False,
}
TRANSLATION_ROLE = (
    "你是《从零开始的异世界生活》小说的简体中文翻译官。"
    "将日文译为自然、流畅的中文小说，保留原意、情节、人物口吻、语气、留白和叙述视角。"
    "原文是编号段落列表。为每个 id 按原顺序返回且只返回一项，把该段译文放入对应的 translation 字段。"
    "每段须译全，不可丢失、合并或把内容挪到相邻段，使用「」表示对白。"
    "不要在一个 translation 字段中输出多段，也不要把同一段译文复制给不同的原文。"
    "使用给定的术语译法，不改写剧情，不扩写心理活动，不附注释。"
    "原文中的 ⟦RE0_…⟧ 标记须照抄，保留出现次数。"
    "若有上文译文，仅用于理解指代、语气和前情，不把它重复译入本次结果。"
)
SCENE_BREAK = re.compile(r"(?m)^[ \t\u3000]*(" + re.escape(SEGMENT_SPLIT) + r")[ \t\u3000]*$")
CHINESE_SCENE_BREAK = re.compile(r"(?m)^[ \t\u3000]*※(?:[ \t\u3000]*※)+[ \t\u3000]*$")
PARAGRAPH = re.compile(r".+?(?:\n(?:[ \t\u3000]*\n)+|\Z)", re.DOTALL)
PARAGRAPH_BREAK = re.compile(r"\n(?:[ \t\u3000]*\n)+")
SENTENCE_END = re.compile(r"[。！？!?][」』）”]*|\n")
PROTECTED_TERMS = {
    "エミリア": "⟦RE0_EMILIA⟧",
    "エミリアたん": "⟦RE0_EMILIA_TAN⟧",
}
QUOTED_LETTERS = {"E": "⟦RE0_ASCII_E⟧", "Ｅ": "⟦RE0_WIDE_E⟧"}
LATIN_E = re.compile(r"(?<![a-z0-9])[e](?![a-z0-9]|[.・·]m[.・·][tm])", re.IGNORECASE)
# 短对白容易自然译成相同文字，只拦截有足够辨识度的整段复用。
MIN_DUPLICATE_LENGTH = 12


def prepare_translation(text, dictionary, is_title=False):
    glossary = {}
    protected = {}

    def protect_term(source, target):
        glossary[source] = target
        marker = PROTECTED_TERMS.get(source)
        if marker and marker not in text:
            protected[marker] = target
            return marker
        return source

    source = dictionary.translate(text, replace_term=protect_term)
    for letter, marker in QUOTED_LETTERS.items():
        if marker not in text:
            source, count = re.subn(r"(?<=[「『])" + letter + r"(?=[」』])", marker, source)
            if count:
                protected[marker] = letter
    role = TRANSLATION_ROLE
    if is_title:
        role += "\n这次只翻译章节标题，保留标题的意象和语气。"
    if glossary:
        role += "\n本段术语：" + json.dumps(glossary, ensure_ascii=False)
    if protected:
        role += "\n标记及其含义：" + json.dumps(protected, ensure_ascii=False)
    blocks = split_blocks(source)
    paragraphs = (block for block in blocks if block is not None)
    payload = json.dumps(
        [{"id": number, "text": paragraph} for number, paragraph in enumerate(paragraphs, 1)],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return role, payload, blocks, protected


def split_blocks(text):
    # 场景分隔符是排版结构，只在写回时插入。
    blocks = []
    for scene in SCENE_BREAK.split(text):
        if scene == SEGMENT_SPLIT:
            blocks.append(None)
        else:
            blocks.extend(part.strip() for part in PARAGRAPH_BREAK.split(scene) if part.strip())
    return blocks


def split_long_paragraph(paragraph, fits):
    while not fits(paragraph):
        left, right = 1, len(paragraph) - 1
        cut = 0
        while left <= right:
            middle = (left + right) // 2
            if fits(paragraph[:middle]):
                cut = middle
                left = middle + 1
            else:
                right = middle - 1
        if not cut:
            raise ValueError("翻译预算不足，无法容纳原文和提示词。")
        boundaries = list(SENTENCE_END.finditer(paragraph, 0, cut))
        if boundaries and paragraph[:boundaries[-1].end()].strip():
            cut = boundaries[-1].end()
        yield paragraph[:cut]
        paragraph = paragraph[cut:]
    if paragraph:
        yield paragraph


def split_body(content, fits, fits_with_reference):
    if not content.strip():
        return []
    if fits(content):
        return [content]

    chunks = []
    for scene in SCENE_BREAK.split(content):
        if not scene.strip():
            continue
        if scene == SEGMENT_SPLIT or fits_with_reference(scene):
            chunks.append(scene)
            continue

        # 只有单个场景放不下时才按段落切分，再回退到句子边界。
        current = ""
        for paragraph in PARAGRAPH.findall(scene):
            for part in split_long_paragraph(paragraph, fits_with_reference):
                if current and not fits_with_reference(current + part):
                    chunks.append(current)
                    current = ""
                current += part
        if current:
            chunks.append(current)
    return chunks


def request_paragraphs(client, encoding, role, payload, output_tokens):
    input_tokens = len(encoding.encode_ordinary(role)) + len(encoding.encode_ordinary(payload))
    if input_tokens + REQUEST_OVERHEAD_TOKENS + output_tokens > TOTAL_TOKEN_BUDGET:
        raise ValueError("单次翻译超出 32K token 预算。")
    request_args = {ARG_ROLE: role, ARG_MAX_COMPLETION_TOKENS: output_tokens}
    if client.model == CHATGPT_6_LUNA:
        request_args[ARG_REASONING_EFFORT] = "none"
    return json.loads(client.translate(payload, args=request_args))["paragraphs"]


def required_terms(source, dictionary):
    if dictionary.pattern is None:
        return {}
    terms = {}
    for match in dictionary.pattern.finditer(source):
        word = match[0]
        # 校验有词边界的片假名、词典标记的固定译名，以及引号内完整出现的词条。
        # 避免将「前代未聞」中的「前代」等普通词误当成专名。
        before = source[match.start() - 1:match.start()] if match.start() else ""
        after = source[match.end():match.end() + 1]
        quoted = before + after in ("『』", "「」")
        if word in dictionary.fixed_terms or re.search(KATAKANA, word) or quoted:
            terms[word] = dictionary.words_dict[word]
    return terms


def restore_paragraph(entry, source, original, protected, terms, name_pattern):
    number = entry["id"]
    translated = entry["translation"].strip()
    if not translated:
        raise TranslationResponseError(f"第 {number} 段为空译文。")
    if (PARAGRAPH_BREAK.search(translated) or SCENE_BREAK.search(translated)
            or CHINESE_SCENE_BREAK.search(translated)):
        raise TranslationResponseError(f"第 {number} 段混入了其他段落或场景分隔符。")
    if original.startswith("「") and original.endswith("」") and not (
        translated.startswith(("「", '"', "“")) and translated.endswith(("」", '"', "”"))
    ):
        raise TranslationResponseError(f"第 {number} 段缺少对白引号。")

    for marker, target in protected.items():
        expected = source.count(marker)
        actual = translated.count(marker)
        if marker in PROTECTED_TERMS.values():
            if actual > expected:
                raise TranslationResponseError(f"第 {number} 段重复了术语标记 {marker}。")
        elif actual != expected:
            raise TranslationResponseError(f"第 {number} 段未保留术语标记 {marker}。")
        translated = translated.replace(marker, target)

    if "⟦RE0_" in translated:
        raise TranslationResponseError(f"第 {number} 段出现未知术语标记。")

    # 全名和昵称分别校验，不能用「艾米莉娅碳」冒充「艾米莉娅」。
    actual_names = set(name_pattern.findall(translated)) if name_pattern else set()
    compact = re.sub(r"[\s・·]", "", translated)
    for term, target in terms.items():
        marker = PROTECTED_TERMS.get(term)
        present = target in actual_names if marker else re.sub(r"[\s・·]", "", target) in compact
        if not present:
            label = f"（{marker}）" if marker else ""
            raise TranslationResponseError(f"第 {number} 段缺少词典译名「{target}」{label}。")

    if "エミリアたん" in original and len(LATIN_E.findall(normalize("NFKC", translated))) > len(
        LATIN_E.findall(normalize("NFKC", original))
    ):
        raise TranslationResponseError(f"第 {number} 段出现了原文没有的 E，疑似用字母替代「艾米莉娅碳」。")
    return translated


def paragraph_key(text):
    return "".join(char for char in normalize("NFKC", text).casefold() if char.isalnum())


def translate_part(client, dictionary, encoding, text, output_tokens, reference="", is_title=False, seen=None):
    role, payload, blocks, protected = prepare_translation(text, dictionary, is_title)
    request_role = role + REFERENCE_HEADER + reference if reference else role
    paragraphs = [block for block in blocks if block is not None]
    originals = [block for block in split_blocks(text) if block is not None]
    if len(paragraphs) != len(originals):
        raise ValueError("术语处理改变了原文的段落结构。")
    result = request_paragraphs(client, encoding, request_role, payload, output_tokens) if paragraphs else []
    ids = Counter(entry["id"] for entry in result)
    unexpected = sorted(ids.keys() - set(range(1, len(paragraphs) + 1)))
    if unexpected:
        log.warn(f"忽略原文不存在的段落编号：{unexpected}。")
    entries = {entry["id"]: entry for entry in result if ids[entry["id"]] == 1}

    names = tuple(dictionary.words_dict[term] for term in PROTECTED_TERMS if term in dictionary.words_dict)
    spellings = sorted(
        {target for target in dictionary.words_dict.values() if target.startswith(names)},
        key=len, reverse=True,
    )
    name_pattern = re.compile("|".join(map(re.escape, spellings))) if spellings else None
    terms = [required_terms(source, dictionary) for source in originals]
    seen = {} if seen is None else seen
    source_keys = {number: paragraph_key(source) for number, source in enumerate(originals, 1)}
    translations = {}
    errors = {}
    copies = defaultdict(list)
    for number, (source, original, expected) in enumerate(zip(paragraphs, originals, terms), 1):
        try:
            if number not in entries:
                raise TranslationResponseError(f"第 {number} 段的编号缺失或重复。")
            translated = restore_paragraph(entries[number], source, original, protected, expected, name_pattern)
        except TranslationResponseError as error:
            errors[number] = error
            continue
        translations[number] = translated
        key = paragraph_key(translated)
        if len(key) >= MIN_DUPLICATE_LENGTH:
            copies[key].append(number)

    # 同一译文若对应不同原文，组内一起重译，避免把误复制的那一段视为正确。
    for key, numbers in copies.items():
        previous = seen.get(key)
        if previous is None and len({source_keys[number] for number in numbers}) == 1:
            seen[key] = source_keys[numbers[0]]
            continue
        for number in numbers:
            if source_keys[number] != previous:
                errors[number] = TranslationResponseError(f"第 {number} 段复制了其他原文段落的译文。")

    for number in sorted(errors):
        error = errors[number]
        log.warn(f"{error} 正在单独重译该段。")
        source = paragraphs[number - 1]
        retry_source = source
        for marker in PROTECTED_TERMS.values():
            if marker in protected:
                retry_source = retry_source.replace(marker, protected[marker])
        single = json.dumps([{"id": number, "text": retry_source}], ensure_ascii=False)
        retry_role = (
            role + "\n这次只翻译给出的一个段落，保留其 id 和原文中的每个 ⟦RE0_…⟧ 标记。"
            "段内各专名须使用词典指定的译名至少一次，不得省略或改写为代词、字母。"
        )
        retry = request_paragraphs(client, encoding, retry_role, single, output_tokens)
        if [item["id"] for item in retry] != [number]:
            raise TranslationResponseError(f"第 {number} 段重译后编号仍不正确。") from error
        translated = restore_paragraph(
            retry[0], source, originals[number - 1], protected, terms[number - 1], name_pattern,
        )
        key = paragraph_key(translated)
        if len(key) >= MIN_DUPLICATE_LENGTH:
            if seen.setdefault(key, source_keys[number]) != source_keys[number]:
                raise TranslationResponseError(f"第 {number} 段重译后仍与其他原文段落重复。") from error
        translations[number] = translated

    translated_blocks = (translations[number] for number in range(1, len(paragraphs) + 1))
    return DOUBLE_CRLF.join(
        SEGMENT_SPLIT if block is None else next(translated_blocks) for block in blocks
    )


def translate(args, filepath, source_path=None):
    log.info("正在准备翻译 [%s]" % filepath)
    with open(source_path or filepath, "r", encoding=CHARSET) as file:
        title, content = split_article(file.read())

    dictionary = WordTranslation()
    dictionary.load_dict()
    client = ChatgptTranslation(
        args.gpt_key,
        proxy_ip=getattr(args, "translation_proxy_host", "127.0.0.1"),
        proxy_port=getattr(args, "translation_proxy_port", 0),
        json_schema=TRANSLATION_SCHEMA,
    )
    try:
        encoding = tiktoken.encoding_for_model(client.model)
    except KeyError:
        encoding = tiktoken.get_encoding("o200k_base")

    def fits(text, reference_budget=0):
        role, payload, _, _ = prepare_translation(text, dictionary)
        input_tokens = len(encoding.encode_ordinary(role)) + len(encoding.encode_ordinary(payload))
        return (
            input_tokens + reference_budget + REQUEST_OVERHEAD_TOKENS + BODY_OUTPUT_TOKENS
            <= TOTAL_TOKEN_BUDGET
        )

    reference_budget = REFERENCE_TOKENS + len(encoding.encode_ordinary(REFERENCE_HEADER)) + 4
    chunks = split_body(content, fits, lambda text: fits(text, reference_budget))
    log.info("正文按 32K token 预算分为 %d 段。" % sum(chunk != SEGMENT_SPLIT for chunk in chunks))
    title = translate_part(client, dictionary, encoding, title, TITLE_OUTPUT_TOKENS, is_title=True)

    parts = []
    reference = ""
    seen = {}
    for chunk in chunks:
        if chunk == SEGMENT_SPLIT:
            parts.append(SEGMENT_SPLIT)
            continue
        translated = translate_part(client, dictionary, encoding, chunk, BODY_OUTPUT_TOKENS, reference, seen=seen)
        parts.append(translated)
        tokens = encoding.encode_ordinary(translated)
        reference = encoding.decode_bytes(tokens[-REFERENCE_TOKENS:]).decode("utf-8", errors="ignore")

    content = DOUBLE_CRLF.join(parts)
    content = re.sub(r'^"', '「', content, flags=re.MULTILINE)
    content = re.sub(r'"$', '」', content, flags=re.MULTILINE)
    content = "%s%s%s" % (DOUBLE_CRLF, content, DOUBLE_CRLF)
    content = convert(args, content)

    target = Path(filepath)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(mode="w", encoding=CHARSET, dir=target.parent, delete=False)
    try:
        with temp:
            temp.write(f"# 『{title}』\n{DATA_SPLIT}{content}")
        os.replace(temp.name, target)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    log.info("翻译完成，译文已存储到 [%s]" % filepath)



def convert(args, data) :

    # 通用字符转换
    data = data.replace(" ", "")
    data = data.replace("《", "『").replace("》", "』")
    data = data.replace("‘", "『").replace("’", "』")
    data = data.replace("“", "「").replace("”", "」")
    data = data.replace("·", "・")
    data = data.replace(SEGMENT_SPLIT, "※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※ ※")

    data = data.replace("\n」「", "\n「")
    data = data.replace("」「\n", "」\n")
    data = data.replace("\n「」", "\n「")
    data = data.replace("「」\n", "」\n")
    data = data.replace("\n」", "\n「")
    data = data.replace("「\n", "」\n")
    data = data.replace("「「", "「")
    data = data.replace("」」", "」")
    return data



if __name__ == "__main__" :
    main(args())

