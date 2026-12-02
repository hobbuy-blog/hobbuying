#!/usr/bin/env python3
"""
1. 既存の sitemap.xml を維持しつつ、index.html に新たに追加された
   公開記事リンクだけを sitemap.xml に自動追記する。
2. サイトマップ内の各記事HTMLから「記事作成日（h1内の日付）」を読み取り、
   <lastmod> を記事作成日（YYYY-MM-DD）に揃える。
3. 更新された sitemap.xml をもとに、検索・アーカイブ用の
   assets/data/articles.json を生成する。
"""

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse, urljoin

ROOT_DIR = Path(__file__).resolve().parent.parent
BASE_URL = "https://hobbuy-blog.github.io/hobbuying"
INDEX_HTML_PATH = ROOT_DIR / "index.html"
SITEMAP_PATH = ROOT_DIR / "sitemap.xml"
OUTPUT_JSON_PATH = ROOT_DIR / "assets" / "data" / "articles.json"

JST = timezone(timedelta(hours=9))

# sitemap.xml への自動追記対象から除外するパス
SITEMAP_AUTO_EXCLUDE = {
    "",
    "index.html",
}

# sitemap.xml には載せるが、アーカイブ「記事一覧」からは除外する固定ページ
ARCHIVE_EXCLUDE_PATHS = {
    "",
    "index.html",
    "archive/index.html",
}


class LinkExtractor(HTMLParser):
    """HTMLからコメント外の <a href="..."> を抽出するパーサー"""

    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.hrefs.append(v.strip())


class ArticleHTMLParser(HTMLParser):
    """個別記事HTMLからタイトル・日付・メタ情報・本文テキストを抽出するパーサー"""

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
                self.keywords = [k.strip() for k in content.split(",") if k.strip()]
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


def extract_article_date(h1_text: str):
    """
    h1内の '- 2025.11.25' や '2025/11/25' 形式から日付を抽出する。
    見つからない場合は None を返す。
    """
    m = re.search(r"(20\d{2})[./-](\d{1,2})[./-](\d{1,2})", h1_text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}", y, mo, d
    return None


def parse_fallback_date(lastmod: str):
    m = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", lastmod or "")
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}", y, mo, d
    return "1970-01-01", 1970, 1, 1


def clean_title(raw_title: str, raw_h1: str) -> str:
    h1_clean = re.sub(r"\s*[-–—]\s*20\d{2}[./-]\d{1,2}[./-]\d{1,2}\s*$", "", raw_h1).strip()
    if h1_clean:
        return h1_clean
    title_clean = re.sub(r"\s*\|\s*Hobbuy Blog.*$", "", raw_title).strip()
    return title_clean or "無題の記事"


def xml_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def load_existing_sitemap():
    entries = {}
    if not SITEMAP_PATH.exists():
        return entries

    tree = ET.parse(SITEMAP_PATH)
    root = tree.getroot()
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

    for url_elem in root.findall("sm:url", ns):
        loc_elem = url_elem.find("sm:loc", ns)
        if loc_elem is None or not loc_elem.text:
            continue
        loc = loc_elem.text.strip()

        lastmod_elem = url_elem.find("sm:lastmod", ns)
        changefreq_elem = url_elem.find("sm:changefreq", ns)
        priority_elem = url_elem.find("sm:priority", ns)

        entries[loc] = {
            "lastmod": (lastmod_elem.text or "").strip() if lastmod_elem is not None else "",
            "changefreq": (changefreq_elem.text or "").strip() if changefreq_elem is not None else "monthly",
            "priority": (priority_elem.text or "").strip() if priority_elem is not None else "0.8000",
        }
    return entries


def extract_index_links():
    if not INDEX_HTML_PATH.exists():
        return []

    html_text = INDEX_HTML_PATH.read_text(encoding="utf-8", errors="ignore")
    extractor = LinkExtractor()
    extractor.feed(html_text)

    rel_paths = []
    seen = set()
    base_with_slash = BASE_URL.rstrip("/") + "/"

    for href in extractor.hrefs:
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full_url = urljoin(base_with_slash, href)
        parsed = urlparse(full_url)

        if not f"{parsed.scheme}://{parsed.netloc}{parsed.path}".startswith(base_with_slash):
            continue

        rel_path = parsed.path[len(urlparse(base_with_slash).path):]
        if rel_path in SITEMAP_AUTO_EXCLUDE or not rel_path.endswith(".html"):
            continue

        target_file = ROOT_DIR / rel_path
        if not target_file.exists():
            continue

        if rel_path not in seen:
            seen.add(rel_path)
            rel_paths.append(rel_path)

    return rel_paths


def save_sitemap(entries: dict):
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">',
    ]
    for loc, meta in entries.items():
        lines.append("  <url>")
        lines.append(f"    <loc>{xml_escape(loc)}</loc>")
        if meta.get("lastmod"):
            lines.append(f"    <lastmod>{xml_escape(meta['lastmod'])}</lastmod>")
        if meta.get("changefreq"):
            lines.append(f"    <changefreq>{xml_escape(meta['changefreq'])}</changefreq>")
        if meta.get("priority"):
            lines.append(f"    <priority>{xml_escape(meta['priority'])}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    SITEMAP_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    sitemap_entries = load_existing_sitemap()
    index_rel_paths = extract_index_links()
    today_iso = datetime.now(JST).strftime("%Y-%m-%d")

    # 1. index.html に新たに追加されたURLを sitemap_entries に追加
    added_count = 0
    for rel_path in index_rel_paths:
        loc = f"{BASE_URL}/{rel_path}"
        if loc not in sitemap_entries:
            sitemap_entries[loc] = {
                "lastmod": today_iso,
                "changefreq": "monthly",
                "priority": "0.8000",
            }
            added_count += 1
            print(f"[ADD to sitemap] {loc}")

    # 2. 全エントリのHTMLを解析し、<lastmod> を記事作成日に揃えつつ articles.json 用データを構築
    articles = []
    base_with_slash = BASE_URL.rstrip("/") + "/"

    for loc, meta in sitemap_entries.items():
        if not loc.startswith(base_with_slash):
            continue

        rel_path = loc[len(base_with_slash):]
        html_file = ROOT_DIR / ("index.html" if rel_path == "" else rel_path)
        if not html_file.exists():
            print(f"[SKIP] ファイルが存在しません: {html_file}")
            continue

        html_text = html_file.read_text(encoding="utf-8", errors="ignore")
        parser = ArticleHTMLParser()
        parser.feed(html_text)

        raw_title = unescape("".join(parser.title_parts)).strip()
        raw_h1 = unescape("".join(parser.h1_parts)).strip()
        title = clean_title(raw_title, raw_h1)

        # 記事内の作成日（h1内の日付）が取れたら <lastmod> をそれに揃える
        extracted = extract_article_date(raw_h1)
        if extracted:
            date_str, year, month, day = extracted
            meta["lastmod"] = date_str
        else:
            date_str, year, month, day = parse_fallback_date(meta.get("lastmod", ""))

        if rel_path in ARCHIVE_EXCLUDE_PATHS or not rel_path.endswith(".html"):
            continue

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

    # 3. 更新された sitemap.xml を保存
    save_sitemap(sitemap_entries)
    print(f"[OK] sitemap.xml を保存しました（新規追加: {added_count} 件 / 全 {len(sitemap_entries)} URL）")

    # 4. articles.json を新しい日付順で保存
    articles.sort(key=lambda x: x["date"], reverse=True)
    OUTPUT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_JSON_PATH.write_text(
        json.dumps(articles, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[OK] articles.json を更新しました（{len(articles)} 記事）")


if __name__ == "__main__":
    main()
