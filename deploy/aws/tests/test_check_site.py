"""Check that deployment smoke tests detect broken or exposed website artifacts."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_site import check_site


HTML = b'<html><head><link rel="stylesheet" href="./assets/site.css"></head><body><script src="./assets/site.js"></script></body></html>'


class WebsiteChecks(unittest.TestCase):
    def setUp(self):
        self.files = {
            '/': ('text/html', HTML), '/index.html': ('text/html', HTML), '/exam.html': ('text/html', HTML),
            '/camera.html': ('text/html', HTML),
            '/assets/site.js': ('application/javascript', b'console.log("site")'),
            '/assets/site.css': ('text/css', b'body {}'),
            '/monitor-assets/ort-wasm-simd-threaded.wasm': ('application/wasm', b'\x00asm'),
            '/monitor-assets/silero_vad_v5.onnx': ('application/octet-stream', b'model'),
            '/monitor-assets/vad.worklet.bundle.min.js': ('application/javascript', b'worklet'),
            '/monitor-assets/ort-wasm-simd-threaded.mjs': ('application/javascript', b'runtime'),
        }
        files = self.files

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path not in files:
                    self.send_error(404)
                    return
                mime, content = files[self.path]
                self.send_response(200)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Security-Policy', "default-src 'self'")
                self.send_header('Permissions-Policy', 'camera=(self), microphone=(self)')
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_complete_site_passes(self):
        check_site(self.url)

    def test_broken_learner_page_is_not_hidden_by_valid_admin_page(self):
        self.files['/exam.html'] = ('text/html', b'<html>No application scripts</html>')
        with self.assertRaisesRegex(RuntimeError, 'scripts missing'):
            check_site(self.url)

    def test_broken_phone_page_is_not_hidden_by_valid_exam_page(self):
        self.files['/camera.html'] = ('text/html', b'<html>No application scripts</html>')
        with self.assertRaisesRegex(RuntimeError, 'scripts missing'):
            check_site(self.url)

    def test_wasm_with_wrong_mime_fails(self):
        self.files['/monitor-assets/ort-wasm-simd-threaded.wasm'] = ('text/html', b'<html>fallback</html>')
        with self.assertRaisesRegex(RuntimeError, 'Monitoring asset'):
            check_site(self.url)

    def test_published_environment_file_fails(self):
        self.files['/.env'] = ('text/plain', b'SYNTHETIC_EXAMPLE=value')
        with self.assertRaisesRegex(RuntimeError, 'Private/development path'):
            check_site(self.url)

    def test_external_script_is_rejected_before_fetch(self):
        self.files['/'] = ('text/html', b'<html><script src="https://example.invalid/remote.js"></script></html>')
        with self.assertRaisesRegex(RuntimeError, 'Unexpected website asset'):
            check_site(self.url)


if __name__ == '__main__':
    unittest.main()
