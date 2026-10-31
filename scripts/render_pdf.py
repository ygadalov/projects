#!/usr/bin/env python3
"""Print a local HTML document with its existing print CSS; preserve originals."""
import argparse
import os
from pathlib import Path
import shutil
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import quote, urlsplit

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--chromium', default=shutil.which('chromium'))
    parser.add_argument('--offline', action='store_true',
                        help='block remote resources; use fallback fonts (layout may differ)')
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    output = args.output.resolve()
    if source.suffix.lower() not in {'.html', '.htm'}:
        parser.error('source must be an HTML file')
    if output.suffix.lower() != '.pdf':
        parser.error('output must have a .pdf extension')
    if output.exists():
        parser.error('output already exists; choose a new filename')
    output.parent.mkdir(parents=True, exist_ok=True)
    launch = {'headless': True}
    if args.chromium:
        launch['executable_path'] = args.chromium
    proxy = os.environ.get('HTTPS_PROXY') or os.environ.get('https_proxy')
    if proxy:
        launch['proxy'] = {'server': proxy, 'bypass': 'localhost,127.0.0.1'}
    # Serve locally: managed Chromium may prohibit file:// navigation.
    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0),
                                partial(QuietHandler, directory=str(source.parent)))
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(**launch)
            try:
                page = browser.new_page()
                failures = []
                if args.offline:
                    page.route('http://**/*', lambda route: route.continue_()
                               if urlsplit(route.request.url).hostname == '127.0.0.1'
                               else route.abort())
                    page.route('https://**/*', lambda route: route.abort())
                    print('Offline rendering: remote resources blocked; fallback fonts may change pagination.')
                # A favicon is browser chrome, not printable document content.
                page.route('**/favicon.svg', lambda route: route.fulfill(status=204, body=''))
                page.on('requestfailed', lambda r: failures.append(r.url)
                        if not (args.offline and urlsplit(r.url).hostname != '127.0.0.1') else None)
                page.on('response', lambda r: failures.append(r.url) if r.status >= 400 else None)
                page.goto(f'http://127.0.0.1:{server.server_port}/{quote(source.name)}',
                          wait_until='networkidle', timeout=60000)
                page.emulate_media(media='print')
                # Some source styles declare .toolbar after .no-print, overriding it.
                page.add_style_tag(content='@media print { .no-print { display: none !important; } }')
                page.evaluate('document.fonts.ready')
                if failures:
                    raise RuntimeError('Document resources failed to load; PDF was not saved')
                data = page.pdf(format='A4', prefer_css_page_size=True,
                                print_background=True, display_header_footer=False)
                # Exclusive creation protects existing documents, including concurrent writes.
                with output.open('xb') as target:
                    target.write(data)
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
    print(f'Saved {output} ({len(data)} bytes)')


if __name__ == '__main__':
    main()
