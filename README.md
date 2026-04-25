# Site Crawler

A python script that crawls a website from a starting URL, localizes all assets, and saves every HTML page so it can be opened offline.

## Features

- Crawls pages only on the same domain and under the same starting path prefix
- Downloads images, scripts, CSS, fonts, and other linked assets
- Rewrites asset references so pages work offline
- Generates a Markdown file for every downloaded HTML page
- Keeps pages within the current route path and does not crawl parent routes

## Installation

1. Install Python 3.11 or later.
2. Create a virtual environment (recommended):

```bash
python3 -m venv .venv
source .venv/bin/activate
```

3. Install dependencies:

```bash
pip install -r requirements.txt
```

## Usage

Run the crawler with the starting URL:

```bash
python crawler.py https://example.com/path/to/start
```

Options:

- `-o`, `--output`: output directory for the offline copy
- `-m`, `--max-pages`: maximum number of pages to crawl
- `-v`, `--verbose`: show detailed progress

Example:

```bash
python crawler.py https://example.com/blog -o offline-site -v
```

## How it works

- The script begins from the provided URL.
- It only follows links that remain on the same domain and that start with the same path prefix as the starting URL.
- It downloads each referenced image, script, CSS file and embedded asset.
- CSS files are scanned for `url(...)` and `@import` references so fonts and other resources are also localized.
- Each downloaded HTML page receives an additional Markdown file containing a plain-text summary of the page.

## Notes

- The crawler does not follow links to a different domain.
- It also does not crawl parent routes of the provided starting path.
- If a page references external assets, the script attempts to download those assets and rewrite the links.
- For best results, test the offline output by opening `index.html` in the generated output folder.
