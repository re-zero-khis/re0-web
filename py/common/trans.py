#!/usr/bin/env python
# -*- coding: utf-8 -*-

import re
from collections import defaultdict
from pathlib import Path

from color_log.clog import log

from common.settings import CHARSET


DICT_PATH = Path(__file__).resolve().parents[2] / "mdbook/src/markdown/translation.md"
KATAKANA = "[ァ-ヺー]"
FIXED_TERM = "<!-- 固定译名 -->"


class WordTranslation:
    def __init__(self, dict_path=DICT_PATH):
        self.dict_path = dict_path
        self.words_dict = {}
        self.fixed_terms = set()
        self.pattern = None

    def load_dict(self):
        log.info("正在读取专有名词翻译字典 ...")
        words = {}
        fixed_terms = set()
        name_parts = defaultdict(set)
        section = ""
        with open(self.dict_path, encoding=CHARSET) as file:
            for line in file:
                if line.startswith("## "):
                    section = line.strip()[3:]
                if not line.startswith("|"):
                    continue
                cells = line.split("|", 3)
                if len(cells) < 4:
                    continue
                source, target = cells[1].strip(), cells[2].strip()
                if self._invalid(source) or self._invalid(target):
                    continue

                words[source] = target
                if FIXED_TERM in cells[3]:
                    fixed_terms.add(source)
                if section == "人名":
                    jp_parts = [part.strip() for part in source.split("・")]
                    zh_parts = [part.strip() for part in target.split("・")]
                    if len(jp_parts) == len(zh_parts) and len(jp_parts) > 1:
                        for jp, zh in zip(jp_parts, zh_parts):
                            if len(jp) > 1 and not self._invalid(zh):
                                name_parts[jp].add(zh)

        # 显式词条优先。只从人名表补足各处写法一致的姓名部件。
        for name, translations in name_parts.items():
            if len(translations) == 1:
                words.setdefault(name, next(iter(translations)))

        self.words_dict = words
        self.fixed_terms = fixed_terms
        alternatives = []
        for word in sorted(words, key=len, reverse=True):
            pattern = re.escape(word)
            if re.fullmatch(KATAKANA, word[0]):
                pattern = f"(?<!{KATAKANA})" + pattern
            if re.fullmatch(KATAKANA, word[-1]):
                pattern += f"(?!{KATAKANA})"
            alternatives.append(pattern)
        self.pattern = re.compile("|".join(alternatives)) if alternatives else None
        log.info("共读取专有名词 [%i] 个。" % len(words))
        return words

    @staticmethod
    def _invalid(word):
        return word in ("", "-", "日文", "中文译名") or re.search(r"[?？]|^:?-+:?$", word) is not None

    def translate(self, data, replace_term=None):
        if self.pattern is None:
            return data
        if replace_term is None:
            return self.pattern.sub(lambda match: self.words_dict[match[0]], data)
        return self.pattern.sub(lambda match: replace_term(match[0], self.words_dict[match[0]]), data)
