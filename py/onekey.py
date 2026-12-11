#!/usr/bin/env python
# -*- coding: utf-8 -*-
# --------------------------------------------
# env: python3
# --------------------------------------------
# 从MF文库原版连载网站中爬取小说内容（需要翻墙）
# --------------------------------------------


import argparse
from pathlib import Path
import re

from common.settings import *
from common.utils import *
from translate import translate
from crawler import crawler
from format import format_file
from index import update_index
from color_log.clog import log


CRAWLER_PATH = "./py/crawler.paths"
CHAPTER_NAME = re.compile(r"^第([一二三四五六七八九十]+|[0-9０-９]+)章")
CHAPTER_DIGITS = "〇一二三四五六七八九"


def args() :
    parser = argparse.ArgumentParser(
        prog='', # 会被 usage 覆盖
        usage='python ./py/onekey.py',  
        description='一键爬取最新的 re0 章节',  
        epilog='更多参数可用 python ./py/onekey.py -h 查看'
    )

    parser.add_argument('-g', '--git', dest='git', type=str, default=GIT_CRAWL_PWD, help='Github Action 的启动密码（避免被 Fork 时别人可以直接运行，导致目标站点被 DDos）')

    # 爬虫参数
    parser.add_argument('-r', '--read', dest='read', action='store_true', default=False, help='是否读取 crawler.paths 中的文件路径代替爬虫（一般用于测试或已爬取文件）')
    parser.add_argument('-c', '--proxy', dest='proxy', action='store_true', default=False, help='是否启用 HTTP 爬虫代理')
    parser.add_argument('-s', '--host', dest='host', type=str, default="127.0.0.1", help='HTTP 代理 IP')
    parser.add_argument('-p', '--port', dest='port', type=int, default=0, help='HTTP 代理端口')

    # 翻译参数
    parser.add_argument("--translation-proxy-host", default="127.0.0.1", help="翻译 API 的 HTTP 代理地址")
    parser.add_argument("--translation-proxy-port", type=int, default=0, help="翻译 API 的 HTTP 代理端口（默认直连）")
    parser.add_argument('-i', '--api_id', dest='api_id', type=str, default="", help='腾讯翻译 API ID')
    parser.add_argument('-k', '--api_key', dest='api_key', type=str, default="", help='腾讯翻译 API KEY')
    parser.add_argument('-a', '--gpt_key', dest='gpt_key', type=str, default="", help='ChatGPT KEY')
    return parser.parse_args()



def main(args) :
    if args.git != GIT_CRAWL_PWD :
        # Github Action 调用了 -g 参数，若仓库没有设置 secrets.CRAWL_PWD 会赋予为空值
        # 导致验证 Github Action 的 secrets.CRAWL_PWD 失败，爬虫进程终止执行
        # 目的是在仓库被 Fork 时，可以保护目标站点不被 DDos
        exit(0)


    log.info('正在爬取网页内容 ...')
    if args.read:
        with open(CRAWLER_PATH, encoding=CHARSET) as file:
            for line in file:
                if line.strip():
                    update_chapter(args, line.strip())
    else:
        crawler(args, on_download=lambda path: update_chapter(args, path))

    log.info('全部章节已处理完成.')
    


def update_chapter(args, src_path) :
    log.info('正在处理: %s' % src_path)
    jp_path = find_snk_path(src_path, JP_NAME)
    ch_path = find_snk_path(src_path, CH_NAME)

    if jp_path is None or ch_path is None :
        log.warn("跳过没有主线章节编号的条目：%s" % src_path)
        return

    log.info('正在机翻: %s' % ch_path)
    translate(args, ch_path, source_path=src_path)

    log.info('正在复制文件: %s' % src_path)
    copy(src_path, jp_path)

    log.info('正在格式化 ...')
    format_file(jp_path)
    format_file(ch_path)

    log.info('正在更新目录索引 ...')
    chapter_label = CHAPTER_NAME.match(Path(src_path).parent.name)[0]
    update_index(jp_path, chapter_label)
    update_index(ch_path, chapter_label)




def find_snk_path(src_path, lang):
    source = Path(src_path)
    chapter = CHAPTER_NAME.match(source.parent.name)
    if not chapter:
        return None
    numeral = chapter[1]
    if numeral.isdecimal():
        number = int(numeral)
    elif len(numeral) == 1 and numeral != "十":
        number = CHAPTER_DIGITS.index(numeral)
    else:
        tens, delimiter, ones = numeral.partition("十")
        if not delimiter or len(tens) > 1 or len(ones) > 1 or "十" in ones:
            return None
        number = 10 * CHAPTER_DIGITS.index(tens or "一") + CHAPTER_DIGITS.index(ones or "〇")
    if not 1 <= number <= 99:
        return None
    return str(Path(MD_DIR) / lang / f"chapter{number * 10:03d}" / source.name)


if __name__ == '__main__' :
    main(args())
