#!/usr/bin/env python
# -*- coding: utf-8 -*-
# --------------------------------------------
# 从MF文库原版连载网站中爬取小说内容（需要翻墙）
# --------------------------------------------
# usage: 
#   python ./py/crawler.py -c -s "127.0.0.1" -p 8888
# --------------------------------------------

import os
import requests
import re
import time
import argparse
from common.settings import *
from color_log.clog import log


PY_DIR = './py'
PROGRESS_FILE = '%s/progress.bar' % PY_DIR
DOWNLOAD_DIR = '%s/downloads' % PY_DIR
HOME_URL = 'https://ncode.syosetu.com/n2267be'
HTTP_403_RETRY_DELAYS = (10, 30)
PAGE_LINK = re.compile(r'href="/n2267be/\?p=(\d+)"')
EPISODE_LINK = re.compile(r'<a href="(/n2267be/\d+/)" class="p-eplist__subtitle">([^<]+)</a>')
HEADER = {
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3',
    'Accept-Encoding': 'gzip, deflate',
    'Accept-Language': 'zh-CN,zh;q=0.9',
    'Host': 'ncode.syosetu.com',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/76.0.3809.100 Safari/537.36'
}


def args() :
    parser = argparse.ArgumentParser(
        prog='', # 会被 usage 覆盖
        usage='python ./py/crawler.py',  
        description='一键爬取最新的 re0 章节',  
        epilog='更多参数可用 python ./py/crawler.py -h 查看'
    )
    parser.add_argument('-c', '--proxy', dest='proxy', action='store_true', default=False, help='是否启用 HTTP 爬虫代理')
    parser.add_argument('-s', '--host', dest='host', type=str, default="127.0.0.1", help='HTTP 代理 IP')
    parser.add_argument('-p', '--port', dest='port', type=int, default=0, help='HTTP 代理端口')
    parser.add_argument("--probe-page", type=int, help="只检查指定目录页及章节链接")
    options = parser.parse_args()
    if options.probe_page is not None:
        if options.probe_page < 1:
            parser.error("--probe-page 必须大于 0")
        if options.proxy and not 1 <= options.port <= 65535:
            parser.error("使用代理检查目录时，--port 必须在 1 到 65535 之间")
    return options
    


def main(args) :
    if args.probe_page is None:
        crawler(args)
        return
    episodes = index_episodes(http_request(args, HOME_URL, args.probe_page), args.probe_page)
    log.info(f"作品目录第 {args.probe_page} 页抓取成功，识别到 {len(episodes)} 个章节链接。")



def index_episodes(html, page):
    episodes = EPISODE_LINK.findall(html)
    if not episodes:
        raise ValueError(f"作品目录第 {page} 页没有可识别的章节链接。")
    return episodes


def crawler(args, on_download=None):
    first_page = http_request(args, HOME_URL)
    last_page = max([1, *map(int, PAGE_LINK.findall(first_page))])
    progress = load_progress()
    pending = {}
    for page in range(last_page, 0, -1):
        html = first_page if page == 1 else http_request(args, HOME_URL, page)
        episodes = index_episodes(html, page)
        reached_progress = False
        for uri, title in episodes:
            episode_id = int(uri.rstrip("/").rsplit("/", 1)[1])
            if episode_id > progress:
                pending[episode_id] = (uri, title)
            else:
                reached_progress = True
        if reached_progress:
            break
        if page > 1:
            time.sleep(2)

    save_paths = []
    for episode_id in sorted(pending):
        uri, title = pending[episode_id]
        save_path = save_page(args, uri, conver_full_char(title), checkpoint=False)
        if save_path is None:
            continue
        if on_download is not None:
            on_download(save_path)
        save_progress(episode_id)
        save_paths.append(save_path)
        time.sleep(2)
    return save_paths


# 全角转半角
def conver_full_char(text) :
    text = text.strip()
    text = text.replace('０　　', '00　')
    text = text.replace('１　　', '01　')
    text = text.replace('２　　', '02　')
    text = text.replace('３　　', '03　')
    text = text.replace('４　　', '04　')
    text = text.replace('５　　', '05　')
    text = text.replace('６　　', '06　')
    text = text.replace('７　　', '07　')
    text = text.replace('８　　', '08　')
    text = text.replace('９　　', '09　')
    text = text.replace('０', '0')
    text = text.replace('１', '1')
    text = text.replace('２', '2')
    text = text.replace('３', '3')
    text = text.replace('４', '4')
    text = text.replace('５', '5')
    text = text.replace('６', '6')
    text = text.replace('７', '7')
    text = text.replace('８', '8')
    text = text.replace('９', '9')
    text = text.replace('Ａ', 'A')
    text = text.replace('Ｂ', 'B')
    return text



# 保存页面内容到本地
def save_page(args, uri, html_title, checkpoint=True) :

    # 解析 html 标题获取必要参数
    grps = re.findall(r'(\D+?)(\d*)([a-z]?)　(.+)', html_title)[0]
    chapter = grps[0].strip()
    idx1 = grps[1].strip()
    if idx1:
        idx1 = idx1.zfill(2)
    idx2 = grps[2].strip()
    chapter_idx = "%s%s" % (idx1, "" if not idx2 else ("-" + idx2))
    chapter_idx = chapter_idx if chapter_idx else ('%i' % time.time())    # 若无分节编号，则使用时间戳代替
    chapter_title = grps[3]
    chapter_dir = create_chapter_dir(chapter)

    # 检查爬虫进度
    log.info('* [%s](chapter/%s.md)' % (html_title, chapter_idx))
    urlidx = get_chapter_index(uri)
    if urlidx < 0 :
        log.info('%s : Skip Download' % uri)
        return None
    
    # 爬取章节内容
    page_url = '%s/%i' % (HOME_URL, urlidx)
    html = http_request(args, page_url)
    content = parse_html(chapter_title, html)

    # 保存章节内容
    save_path = '%s/%s.md' % (chapter_dir, chapter_idx)
    with open(save_path, 'w+', encoding='utf-8') as file :
        file.write(content)

    # 保存爬虫进度
    if checkpoint:
        save_progress(urlidx)
    log.info('%s : Finish Download' % uri)
    return save_path



# 检查当前页面是否已经下载过
# 若已下载过则返回 -1
def get_chapter_index(uri) :
    urlidx = -1
    mth = re.search(r'/(\d+)/', uri)
    if mth :
        urlidx = int(mth.group(1))
        last_urlidx = load_progress()
        if 0 <= urlidx and urlidx <= last_urlidx  :
            urlidx = -1
    else :
        log.debug("[跳过] 这不是章节的链接: %s" % uri)
    return urlidx


# 创建本地的章节目录
def create_chapter_dir(chapter):
    chapter_dir = '%s/%s' % (DOWNLOAD_DIR, chapter)
    os.makedirs(chapter_dir, exist_ok=True)
    return chapter_dir


# 发起 http 请求（支持代理）
def http_request(args, url, page=0):
    params = {"p": page} if page > 0 else {}
    proxy_url = os.getenv("CRAWLER_PROXY_URL", "")
    if args.proxy and args.port > 0:
        proxy_url = "http://%s:%d" % (args.host, args.port)
    proxy = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
    for delay in (*HTTP_403_RETRY_DELAYS, None):
        response = requests.get(url=url, params=params, headers=HEADER, proxies=proxy, timeout=30)
        if response.status_code != 403:
            break
        if delay is None:
            attempts = len(HTTP_403_RETRY_DELAYS) + 1
            raise requests.HTTPError(
                f"爬取 {response.url} 连续 {attempts} 次收到 HTTP 403 Forbidden，已达到重试上限。",
                response=response,
            )
        log.warn(f"爬取 {response.url} 收到 HTTP 403，等待 {delay} 秒后重试。")
        time.sleep(delay)
    response.raise_for_status()
    return response.text


# 解析 html 内容
def parse_html(chapter_title, html) :
    grps = re.findall(r'<p id="L\d+">(.+?)</p>', html)
    cnt = 0
    lines = [
        '# %s\n' % chapter_title, 
        '\n------\n',
        '\n'
    ]
    for line in grps :
        line = line.replace('　', '')
        if '<br />' == line :
            cnt += 1
        else :
            if cnt > 0 :
                lines.append('　\n\n')
                cnt = 0
            lines.append('%s\n\n' % line)
    content = ''.join(lines)
    return content



def load_progress() :
    progress = -1
    if os.path.exists(PROGRESS_FILE) :
        with open(PROGRESS_FILE, 'r') as file :
            progress = int(file.read())
    return progress



def save_progress(progress) :
    with open(PROGRESS_FILE, 'w') as file :
        file.write(str(progress))



if __name__ == '__main__' :
    main(args())

