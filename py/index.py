#!/usr/bin/env python
# -*- coding: utf-8 -*-
# --------------------------------------------
# 更新章节的索引目录
# --------------------------------------------
# usage: 
#   python ./py/index.py -f {update index file path}
# eg:
#   python ./py/index.py -f "./mdbook/src/markdown/ch/chapter070/01.md"
# --------------------------------------------

import re
import argparse
from pathlib import Path

from common.settings import CHARSET, CH_NAME
from common.utils import split_article

SUMMARY_PATH = "./mdbook/src/SUMMARY.md"


def args() :
    parser = argparse.ArgumentParser(
        prog='', # 会被 usage 覆盖
        usage='./py/index.py -f {update index file path}',  
        description='更新指定文件在目录中的索引',  
        epilog='更多参数可用 python ./py/index.py -h 查看'
    )
    parser.add_argument('-f', '--filepath', dest='filepath', type=str, default="", help='待更新索引的文件')
    return parser.parse_args()


def main(args) :
    update_index(args.filepath)



def update_index(filepath, chapter_label=None):
    path = Path(filepath)
    lang, chapter = path.parent.parent.name, path.parent.name
    if chapter_label is None:
        chapter_label = f"第{int(chapter.removeprefix('chapter')) // 10}章"
    title, _ = split_article(path.read_text(encoding=CHARSET))

    tips = "（未润色）" if lang == CH_NAME else ""
    readme_entry = f"- [{path.stem}　『{title}』{tips}]({path.name})"
    update_readme(path.with_name("README.md"), readme_entry, path.name, chapter_label)

    parent_link = f"markdown/{lang}/{chapter}/README.md"
    episode_link = f"markdown/{lang}/{chapter}/{path.name}"
    summary_entry = f"\t* [{path.stem}　『{title}』]({episode_link})"
    update_summary(Path(SUMMARY_PATH), summary_entry, parent_link, episode_link, lang, chapter_label)


def update_readme(filepath, entry, episode, chapter_label):
    if not filepath.exists():
        filepath.write_text(f"## {chapter_label}\n\n{entry}\n", encoding=CHARSET)
        return

    text = filepath.read_text(encoding=CHARSET)
    if f"]({episode})" in text:
        return
    lines = text.splitlines(keepends=True)
    links = [i for i, line in enumerate(lines) if re.match(r"^[-*] \[.*\]\(", line)]
    if links:
        index = links[-1] + 1
    else:
        index = len(lines)
    if index > 0 and not lines[index - 1].endswith("\n"):
        lines[index - 1] += "\n"
    lines.insert(index, entry + "\n")
    filepath.write_text("".join(lines), encoding=CHARSET)


def update_summary(filepath, entry, parent_link, episode_link, lang, chapter_label):
    text = filepath.read_text(encoding=CHARSET)
    if f"]({episode_link})" in text:
        return
    lines = text.splitlines(keepends=True)
    heading = next((i for i, line in enumerate(lines) if f"]({parent_link})" in line), None)
    if heading is None:
        # 现有 mdBook 侧栏只收录中文版；日文继续生成自己的 README。
        if lang != CH_NAME:
            return
        other_chapter = re.compile(r"^[-*] \[.*\]\(markdown/" + re.escape(lang) + r"/(chapter\d+)/README\.md\)")
        chapter = parent_link.split("/")[-2]
        chapter_headings = [(i, match[1]) for i, line in enumerate(lines)
                            if (match := other_chapter.match(line))]
        heading = next((i for i, item in chapter_headings if int(item[7:]) > int(chapter[7:])), None)
        if heading is None:
            heading = end_of_summary_group(lines, chapter_headings[-1][0]) if chapter_headings else len(lines)
        lines.insert(heading, f"* [{chapter_label}]({parent_link})\n")
    index = end_of_summary_group(lines, heading)
    if not lines[index - 1].endswith("\n"):
        lines[index - 1] += "\n"
    lines.insert(index, entry + "\n")
    filepath.write_text("".join(lines), encoding=CHARSET)


def end_of_summary_group(lines, heading):
    index = heading + 1
    while index < len(lines) and lines[index].startswith((" ", "\t")) and lines[index].strip():
        index += 1
    return index


if __name__ == "__main__" :
    main(args())
