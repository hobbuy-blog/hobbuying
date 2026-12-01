#!/usr/bin/env python3
"""
hobbuying/sitemap.xml に掲載されている公開記事HTMLを解析し、
検索・アーカイブ用の hobbuying/assets/data/articles.json を生成するスクリプト。
"""

import json
import re
import xml.etree.ElementTree as ET
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
HOBBUYING_DIR = ROOT_DIR / "hobbuying"
SITEMAP_PATH = HOBBUYING_DIR / "sitemap.xml"
OUTPUT_JSON_PATH = HOBBUYING_DIR / "assets" / "data" / "articles.json"

# 記事一覧・検索対象から除外するパス（トップページやアーカイブ自身など）
EXCLUDE_PATHS = {
    "",
    "index.html",
    "archive/index.html",
}


class ArticleHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.in_h1 = False
        self.in_main = False
        self.skip_depth = 0
        self.title_parts = []
        self.h1_parts = []
        self.body_parts = []
        self.description = ""
        self.keywords = []

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        if tag == "title":
            self.in_title = True
        elif tag == "h1":
            self.in_h1 = True
        elif tag == "main":
            self.in_main = True
        elif tag == "meta":
            name = (attr_dict.get("name") or "").lower()
            content = (attr_dict.get("content") or "").strip()
            if name == "description" and content:
                self.description = content
            elif name == "keywords" and content:
                self.keywords = [
                    k.strip() for k in content.split(",") if k.strip()
                ]
        elif self.in_main and tag in {"script", "style", "nav", "aside"}:
            self.skip_depth += 1
        elif self.in_main and tag in {"p", "br", "li", "h2", "h3", "h4", "tr", "div"}:
            self.body_parts.append(" ")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "h1":
            self.in_h1 = False
        elif tag == "main":
            self.in_main = False
        elif self.in_main and tag in {"script", "style", "nav", "aside"} and self.skip_depth > 0:
            self.skip_depth -= 1

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        if self.in_h1:
            self.h1_parts.append(data)
        if self.in_main and self.skip_depth == 0:
            self.body_parts.append(data)


def parse_date_from_h1_or_lastmod(h1_text: str, lastmod: str):
    """
    h1内の '- 2025.11.25' や '2025/11/25' 形式を優先抽出し、
    見つからなければ sitemap.xml の lastmod ('2025-11-25') を使う。
    """
    m = re.search(r"(20\d{2})[./-](\d{1,2})[./-](\d{1,2})", h1_text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}", y, mo, d

    m2 = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", lastmod or "")
    if m2:
        y, mo, d = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}", y, mo, d

    return "1970-01-01", 1970, 1, 1


def clean_title(raw_title: str, raw_h1: str) -> str:
    # h1に日付が付いている場合は除去してタイトルとして使う
    h1_clean = re.sub(r"\s*[-–—]\s*20\d{2}[./-]\d{1,2}[./-]\d{1,2}\s*$", "", raw_h1).strip()
    if h1_clean:
        return h1_clean
    title_clean = re.sub(r"\s*\|\s*Hobbuy Blog.*$", "", raw_title).strip()
    return title_clean or "無題の記事"


def main():
    if not SITEMAP_PATH.exists():
        raise FileNotFoundError(f"sitemap.xml が見つかりません: {SITEMAP_PATH}")

    tree = ET.parse(SITEMAP_PATH)
    root = tree.getroot()
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

    articles = []

    for url_elem in root.findall("sm:url", ns):
        loc_elem = url_elem.find("sm:loc", ns)
        lastmod_elem = url_elem.find("sm:lastmod", ns)
        if loc_elem is None or not loc_elem.text:
            continue

        loc = loc_elem.text.strip()
        lastmod = (lastmod_elem.text or "").strip() if lastmod_elem is not None else ""

        parsed = urlparse(loc)
        path = parsed.path
        if "/hobbuying/" not in path:
            continue

        rel_path = path.split("/hobbuying/", 1)[1]
        if rel_path in EXCLUDE_PATHS or not rel_path.endswith(".html"):
            continue

        html_file = HOBBUYING_DIR / rel_path
        if not html_file.exists():
            print(f"[SKIP] ファイルが存在しません: {html_file}")
            continue

        html_text = html_file.read_text(encoding="utf-8", errors="ignore")
        parser = ArticleHTMLParser()
        parser.feed(html_text)

        raw_title = unescape("".join(parser.title_parts)).strip()
        raw_h1 = unescape("".join(parser.h1_parts)).strip()
        title = clean_title(raw_title, raw_h1)
        date_str, year, month, day = parse_date_from_h1_or_lastmod(raw_h1, lastmod)

        # 本文テキストを整形（連続空白を1つに圧縮、戻るリンク文言などを軽微に除去）
        body_raw = unescape("".join(parser.body_parts))
        body_clean = re.sub(r"\s+", " ", body_raw).strip()
        body_clean = re.sub(r"←\s*メインページに戻る\s*$", "", body_clean).strip()

        articles.append(
            {
                "title": title,
                "url": f"../{rel_path}",
                "date": date_str,
                "year": year,
                "month": month,
                "day": day,
                "tags": parser.keywords,
                "description": unescape(parser.description).strip(),
                "body": body_clean,
            }
        )

    # 新しい日付順にソート
    articles.sort(key=lambda x: x["date"], reverse=True)

    OUTPUT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_JSON_PATH.write_text(
        json.dumps(articles, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[OK] {len(articles)} 件の記事データを出力しました: {OUTPUT_JSON_PATH}")


if __name__ == "__main__":
    main()
