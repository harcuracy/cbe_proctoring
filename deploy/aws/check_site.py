"""Check published pages, their assets and monitoring files without credentials."""
import argparse
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen


class PageAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'script' and values.get('src'):
            self.assets.add(values['src'])
        if tag == 'link' and values.get('rel') in ('stylesheet', 'modulepreload') and values.get('href'):
            self.assets.add(values['href'])


def check_site(base_url):
    base_url = base_url.rstrip('/') + '/'
    origin = urlsplit(base_url)
    assets = set()
    for page in ('', 'index.html', 'exam.html', 'camera.html'):
        url = urljoin(base_url, page)
        with urlopen(url, timeout=30) as response:
            if response.status != 200 or response.headers.get_content_type() != 'text/html':
                raise RuntimeError('Website HTML unavailable: ' + page)
            if not response.headers.get('Content-Security-Policy') or not response.headers.get('Permissions-Policy'):
                raise RuntimeError('Website security headers missing: ' + page)
            content = response.read(262145)
        if len(content) > 262144 or b'<html' not in content.lower():
            raise RuntimeError('Invalid website HTML: ' + page)
        parser = PageAssets()
        parser.feed(content.decode('utf-8'))
        if not parser.assets:
            raise RuntimeError('Website scripts missing: ' + page)
        for asset in parser.assets:
            target = urlsplit(urljoin(url, asset))
            if (target.scheme, target.netloc) != (origin.scheme, origin.netloc) or not target.path.startswith('/assets/'):
                raise RuntimeError('Unexpected website asset location')
            assets.add(target.geturl())
    for url in sorted(assets):
        with urlopen(url, timeout=30) as response:
            mime = response.headers.get_content_type()
            if response.status != 200 or mime not in ('text/javascript', 'application/javascript', 'text/css'):
                raise RuntimeError('Website asset unavailable: ' + urlsplit(url).path)
    for name, mime, prefix in (
        ('ort-wasm-simd-threaded.wasm', 'application/wasm', b'\x00asm'),
        ('silero_vad_v5.onnx', 'application/octet-stream', None),
        ('vad.worklet.bundle.min.js', 'application/javascript', None),
        ('ort-wasm-simd-threaded.mjs', 'application/javascript', None),
    ):
        with urlopen(urljoin(base_url, 'monitor-assets/' + name), timeout=30) as response:
            actual_mime = response.headers.get_content_type()
            valid_mime = actual_mime == mime or mime == 'application/javascript' and actual_mime == 'text/javascript'
            content = response.read(4)
            if response.status != 200 or not valid_mime or not content or prefix and content != prefix:
                raise RuntimeError('Monitoring asset unavailable or wrong MIME type: ' + name)
    for path in ('demo.html', '.env', 'src/main.js'):
        try:
            with urlopen(urljoin(base_url, path), timeout=30):
                raise RuntimeError('Private/development path was published: ' + path)
        except HTTPError as error:
            if error.code not in (403, 404):
                raise
    print('Website checks passed: exam, phone-camera and admin pages, bundled assets, monitoring assets and excluded development paths.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    check_site(parser.parse_args().url)
