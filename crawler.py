#!/usr/bin/env python3
"""Offline site crawler and asset localizer.

Use this script to mirror all pages reachable from a starting URL within the same domain
and under the same path prefix. It downloads HTML pages, localizes images, scripts,
CSS, fonts and other assets, rewrites links for offline use, and creates a Markdown
summary file for every HTML page.
"""

from __future__ import annotations
import argparse
import os
import re
import sys
from collections import deque
from pathlib import Path
from typing import Dict, Optional, Set, Tuple
from urllib.parse import (ParseResult, quote, unquote, urljoin, urlparse,
                          urlunparse)

import requests
from bs4 import BeautifulSoup
from bs4.element import NavigableString

SAFE_PATH_RE = re.compile(r'[^A-Za-z0-9._-]+')
CSS_URL_RE = re.compile(r'url\(\s*(["\']?)(.*?)\1\s*\)', re.I)
CSS_IMPORT_RE = re.compile(r'@import\s+(?:url\()?(["\']?)(.*?)\1\)?', re.I)

PAGE_EXTENSIONS = {'.html', '.htm', '.php', '.asp', '.aspx', '.jsp', ''}
ASSET_SKIP_SCHEMES = {'mailto', 'tel', 'javascript', 'data'}


class SiteCrawler:
    def __init__(self, start_url: str, output_dir: Path, max_pages: Optional[int] = None, verbose: bool = False):
        self.output_dir = output_dir.resolve()
        self.assets_dir = self.output_dir / '_assets'
        self.max_pages = max_pages
        self.verbose = verbose

        self.start_url = self.normalize_url(start_url)
        if not self.start_url:
            raise ValueError(f'Invalid start URL: {start_url}')

        parsed = urlparse(self.start_url)
        self.scheme = parsed.scheme
        self.domain = parsed.netloc
        self.path_prefix = parsed.path or '/'
        if not self.path_prefix.startswith('/'):
            self.path_prefix = '/' + self.path_prefix
        self.path_prefix = self.path_prefix.rstrip('/') or '/'

        self.visited_pages: Set[str] = set()
        self.downloaded_assets: Dict[str, Path] = {}
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'PythonSiteCrawler/1.0 (+https://github.com)'
        })

        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)

    def log(self, message: str) -> None:
        if self.verbose:
            print(message)

    def normalize_url(self, url: str, base_url: Optional[str] = None) -> Optional[str]:
        if base_url:
            url = urljoin(base_url, url)
        parsed = urlparse(url.strip())
        scheme = parsed.scheme.lower()
        if not scheme:
            scheme = 'http'
        if scheme not in ('http', 'https'):
            return None
        netloc = parsed.netloc.lower()
        if netloc.endswith(':80') and scheme == 'http':
            netloc = netloc[:-3]
        if netloc.endswith(':443') and scheme == 'https':
            netloc = netloc[:-4]
        path = parsed.path or '/'
        path = quote(unquote(path), safe='/-._~!$&\'()*+,;=:@')
        query = parsed.query
        normalized = urlunparse((scheme, netloc, path, '', query, ''))
        return normalized

    def is_same_domain(self, url: str) -> bool:
        parsed = urlparse(url)
        return parsed.scheme in ('http', 'https') and parsed.netloc.lower() == self.domain.lower()

    def is_in_path_scope(self, url: str) -> bool:
        parsed = urlparse(url)
        if not self.is_same_domain(url):
            return False
        path = parsed.path or '/'
        if self.path_prefix == '/':
            return True
        return path == self.path_prefix or path.startswith(self.path_prefix + '/')

    def should_crawl_url(self, url: str) -> bool:
        if not url:
            return False
        if not self.is_in_path_scope(url):
            return False
        parsed = urlparse(url)
        ext = os.path.splitext(parsed.path)[1].lower()
        if ext and ext not in PAGE_EXTENSIONS:
            return False
        if parsed.scheme not in ('http', 'https'):
            return False
        return True

    def url_to_local_page_path(self, url: str) -> Path:
        parsed = urlparse(url)
        safe_parts = [self.safe_path_component(part) for part in parsed.path.split('/') if part != '']
        if parsed.path.endswith('/') or parsed.path == '':
            safe_parts.append('index.html')
        else:
            last_part = safe_parts.pop() if safe_parts else 'index.html'
            name, ext = os.path.splitext(last_part)
            if not ext:
                safe_parts.extend([name, 'index.html'])
            else:
                safe_parts.append(last_part)
        if parsed.query:
            query_token = self.safe_path_component(parsed.query)
            file_name = safe_parts.pop()
            base, ext = os.path.splitext(file_name)
            safe_parts.append(f'{base}__q_{query_token}{ext}')
        page_path = self.output_dir.joinpath(*safe_parts)
        page_path.parent.mkdir(parents=True, exist_ok=True)
        return page_path

    def url_to_local_asset_path(self, url: str) -> Path:
        parsed = urlparse(url)
        netloc = parsed.netloc or self.domain
        path = parsed.path or '/'
        path_parts = [self.safe_path_component(netloc)] + [self.safe_path_component(part) for part in path.split('/') if part != '']
        if path.endswith('/') or path == '/':
            path_parts.append('index')
        if parsed.query:
            query_token = self.safe_path_component(parsed.query)
            if path_parts:
                last = path_parts.pop()
                base, ext = os.path.splitext(last)
                path_parts.append(f'{base}__q_{query_token}{ext}')
        asset_path = self.assets_dir.joinpath(*path_parts)
        asset_path.parent.mkdir(parents=True, exist_ok=True)
        return asset_path

    def safe_path_component(self, component: str) -> str:
        if component == '':
            return ''
        component = unquote(component)
        component = component.strip()
        if not component:
            return '_'
        sanitized = SAFE_PATH_RE.sub('_', component)
        return sanitized.strip('_.-') or '_'

    def fetch(self, url: str) -> Optional[requests.Response]:
        try:
            response = self.session.get(url, timeout=20)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            self.log(f'Warning: failed to fetch {url}: {exc}')
            return None

    def is_html_response(self, response: requests.Response, url: str) -> bool:
        content_type = response.headers.get('Content-Type', '').lower()
        if 'html' in content_type:
            return True
        path = urlparse(url).path
        return os.path.splitext(path)[1].lower() in ('.html', '.htm', '')

    def crawl(self) -> None:
        queue = deque([self.start_url])
        while queue:
            page_url = queue.popleft()
            if page_url in self.visited_pages:
                continue
            if self.max_pages and len(self.visited_pages) >= self.max_pages:
                break
            self.log(f'Crawling page: {page_url}')
            response = self.fetch(page_url)
            if response is None:
                continue
            if not self.is_html_response(response, page_url):
                self.log(f'Skipping non-HTML URL: {page_url}')
                continue
            self.visited_pages.add(page_url)
            page_path = self.url_to_local_page_path(page_url)
            self.save_html_page(page_url, response.text, page_path)
            for link_url in self.extract_links(page_url, response.text):
                if link_url not in self.visited_pages and link_url not in queue and self.should_crawl_url(link_url):
                    queue.append(link_url)

    def save_html_page(self, page_url: str, html_text: str, page_path: Path) -> None:
        soup = BeautifulSoup(html_text, 'html.parser')
        base_tag = soup.find('base', href=True)
        base_url = self.normalize_url(base_tag['href'], page_url) if base_tag else page_url
        self.rewrite_html_for_offline(soup, page_url, page_path.parent, base_url)
        page_path.write_text(soup.prettify(formatter='html'), encoding='utf-8')
        self.log(f'  Saved HTML: {page_path}')
        markdown = self.render_markdown(soup, page_url)
        markdown_path = page_path.with_suffix('.md')
        markdown_path.write_text(markdown, encoding='utf-8')
        self.log(f'  Saved Markdown: {markdown_path}')

    def rewrite_html_for_offline(self, soup: BeautifulSoup, page_url: str, page_dir: Path, base_url: str) -> None:
        self.rewrite_style_tags(soup, page_url, page_dir, base_url)
        self.rewrite_inline_styles(soup, page_url, page_dir, base_url)
        for tag, attr in [
            ('img', 'src'), ('script', 'src'), ('source', 'src'), ('audio', 'src'),
            ('video', 'src'), ('embed', 'src'), ('iframe', 'src'), ('object', 'data')
        ]:
            for element in soup.find_all(tag):
                if not element.has_attr(attr):
                    continue
                original = element[attr]
                new_url = self.normalize_url(original, base_url)
                if not new_url:
                    continue
                if attr == 'src' and element.name == 'img':
                    self.rewrite_img_srcset(element, page_dir, base_url)
                local_asset = self.download_asset(new_url)
                if local_asset:
                    element[attr] = self.local_relative_link(local_asset, page_dir)

        for element in soup.find_all('link'):
            if element.has_attr('href'):
                rel = ' '.join(element.get('rel', [])) if element.get('rel') else ''
                raw = element['href']
                new_url = self.normalize_url(raw, base_url)
                if not new_url:
                    continue
                if rel and any(token in rel.lower() for token in ['stylesheet', 'icon', 'preload', 'shortcut', 'manifest']):
                    local_asset = self.download_asset(new_url)
                    if local_asset:
                        element['href'] = self.local_relative_link(local_asset, page_dir)
                elif element.name == 'link' and element.get('rel') and 'canonical' in rel.lower():
                    if self.should_crawl_url(new_url):
                        local_target = self.url_to_local_page_path(new_url)
                        element['href'] = self.local_relative_link(local_target, page_dir)

        for element in soup.find_all('a'):
            if element.has_attr('href'):
                raw = element['href']
                normalized = self.normalize_url(raw, base_url)
                if normalized and self.should_crawl_url(normalized):
                    local_target = self.url_to_local_page_path(normalized)
                    element['href'] = self.local_relative_link(local_target, page_dir)

    def rewrite_img_srcset(self, element, page_dir: Path, base_url: str) -> None:
        if not element.has_attr('srcset'):
            return
        new_segments = []
        for part in element['srcset'].split(','):
            part = part.strip()
            if not part:
                continue
            pieces = part.split()
            candidate = pieces[0]
            descriptor = ' '.join(pieces[1:])
            normalized = self.normalize_url(candidate, base_url)
            if normalized:
                local_asset = self.download_asset(normalized)
                if local_asset:
                    candidate = self.local_relative_link(local_asset, page_dir)
            new_segments.append(f'{candidate} {descriptor}'.strip())
        element['srcset'] = ', '.join(new_segments)

    def rewrite_style_tags(self, soup: BeautifulSoup, page_url: str, page_dir: Path, base_url: str) -> None:
        for style in soup.find_all('style'):
            if not style.string:
                continue
            rewritten = self.rewrite_css_urls(style.string, page_url, page_dir)
            style.string.replace_with(rewritten)

    def rewrite_inline_styles(self, soup: BeautifulSoup, page_url: str, page_dir: Path, base_url: str) -> None:
        for element in soup.find_all(style=True):
            original_style = element['style']
            rewritten = self.rewrite_css_urls(original_style, page_url, page_dir)
            element['style'] = rewritten

    def local_relative_link(self, target: Path, origin_dir: Path) -> str:
        relative = os.path.relpath(target, origin_dir).replace(os.sep, '/')
        return relative or os.path.basename(target)

    def download_asset(self, asset_url: str) -> Optional[Path]:
        if asset_url in self.downloaded_assets:
            return self.downloaded_assets[asset_url]
        parsed = urlparse(asset_url)
        if parsed.scheme in ASSET_SKIP_SCHEMES:
            return None
        if parsed.scheme == '' and asset_url.startswith('//'):
            asset_url = f'{self.scheme}:{asset_url}'
        if not self.normalize_url(asset_url):
            return None
        self.log(f'  Downloading asset: {asset_url}')
        response = self.fetch(asset_url)
        if response is None:
            return None
        asset_path = self.url_to_local_asset_path(asset_url)
        content_type = response.headers.get('Content-Type', '').lower()
        if 'text/css' in content_type or asset_path.suffix.lower() == '.css':
            css_text = response.text
            css_text = self.rewrite_css_urls(css_text, asset_url, asset_path.parent)
            asset_path.write_text(css_text, encoding='utf-8')
        else:
            asset_path.write_bytes(response.content)
        self.downloaded_assets[asset_url] = asset_path
        return asset_path

    def rewrite_css_urls(self, css_text: str, base_url: str, target_dir: Path) -> str:
        def replace_url(match: re.Match) -> str:
            raw = match.group(2).strip()
            normalized = self.normalize_url(raw, base_url)
            if not normalized:
                return match.group(0)
            local_asset = self.download_asset(normalized)
            if not local_asset:
                return match.group(0)
            rel = self.local_relative_link(local_asset, target_dir)
            return f"url('{rel}')"

        css_text = CSS_URL_RE.sub(replace_url, css_text)

        def replace_import(match: re.Match) -> str:
            raw = match.group(2).strip()
            normalized = self.normalize_url(raw, base_url)
            if not normalized:
                return match.group(0)
            local_asset = self.download_asset(normalized)
            if not local_asset:
                return match.group(0)
            rel = self.local_relative_link(local_asset, target_dir)
            return f"@import url('{rel}')"

        css_text = CSS_IMPORT_RE.sub(replace_import, css_text)
        return css_text

    def extract_links(self, page_url: str, html_text: str) -> Set[str]:
        soup = BeautifulSoup(html_text, 'html.parser')
        links: Set[str] = set()
        for element in soup.find_all(['a', 'link']):
            attr = 'href' if element.name in ('a', 'link') else None
            if not attr or not element.has_attr(attr):
                continue
            raw = element[attr]
            normalized = self.normalize_url(raw, page_url)
            if not normalized:
                continue
            if self.should_crawl_url(normalized):
                links.add(normalized)
        return links

    def render_markdown(self, soup: BeautifulSoup, page_url: str) -> str:
        body = soup.body or soup
        lines = [f'# {soup.title.string.strip()}' if soup.title and soup.title.string else f'# {page_url}', '']

        def render_node(node, indent: int = 0) -> None:
            if isinstance(node, NavigableString):
                text = node.strip()
                if text:
                    lines.append(' ' * indent + text)
                return
            if node.name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
                level = int(node.name[1])
                lines.append(f"{'#' * level} {node.get_text(' ', strip=True)}")
                lines.append('')
                return
            if node.name == 'p':
                text = node.get_text(' ', strip=True)
                if text:
                    lines.append(text)
                    lines.append('')
                return
            if node.name == 'li':
                text = node.get_text(' ', strip=True)
                lines.append(' ' * indent + f'- {text}')
                return
            if node.name in ('ul', 'ol'):
                for child in node.find_all('li', recursive=False):
                    render_node(child, indent)
                lines.append('')
                return
            if node.name == 'pre':
                lines.append('```')
                lines.append(node.get_text())
                lines.append('```')
                lines.append('')
                return
            if node.name == 'img':
                alt = node.get('alt', '').strip()
                src = node.get('src', '').strip()
                lines.append(f'![{alt}]({src})')
                lines.append('')
                return
            if node.name == 'a':
                href = node.get('href', '').strip()
                text = node.get_text(' ', strip=True) or href
                lines.append(f'[{text}]({href})')
                return
            for child in node.children:
                render_node(child, indent)

        for child in body.children:
            render_node(child)
        return '\n'.join(line for line in lines if line is not None)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Site crawler that downloads pages and assets for offline browsing.')
    parser.add_argument('url', help='Start URL for the crawler')
    parser.add_argument('-o', '--output', default='site-copy', help='Output directory for the offline copy')
    parser.add_argument('-m', '--max-pages', type=int, default=None, help='Maximum number of pages to crawl')
    parser.add_argument('-v', '--verbose', action='store_true', help='Print detailed progress during crawling')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_dir = Path(args.output)
    crawler = SiteCrawler(args.url, output_dir, max_pages=args.max_pages, verbose=args.verbose)
    crawler.crawl()
    print(f'Finished crawling. Offline copy stored in: {output_dir}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
