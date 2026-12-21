import http.server
import pathlib
import threading

import pytest
from playwright import sync_api

FORMS_DIR = pathlib.Path(__file__).parent.parent / 'data' / 'forms'
THANK_YOU_PAGE = b'<html><body><h1>Thank you for applying</h1></body></html>'
ERROR_PAGE = b'<html><body><h1>Something went wrong</h1></body></html>'


class FormServer:
    """Serve the saved forms on localhost and record what is posted, so no real site is opened."""

    def __init__(self) -> None:
        self.posts: list[bytes] = []
        self.gets: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.gets.append(self.path)
                if self.path.startswith('/closed'):
                    self._answer(body=b'<html><body>Not found</body></html>', status=404)
                    return
                name = self.path.lstrip('/')
                path = FORMS_DIR / name
                body = path.read_bytes() if path.is_file() else b'<html><body></body></html>'
                self._answer(body=body)

            def do_POST(self) -> None:
                outer.posts.append(self.rfile.read(int(self.headers['Content-Length'])))
                self._answer(body=ERROR_PAGE if self.path == '/fail' else THANK_YOU_PAGE)

            def _answer(self, body: bytes, status: int = 200) -> None:
                self.send_response(status)
                self.send_header('Content-Type', 'text/html')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, name: str) -> str:
        return f'http://127.0.0.1:{self._server.server_port}/{name}'

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def form_server():
    server = FormServer()
    yield server
    server.close()


def _chromium_is_installed() -> bool:
    with sync_api.sync_playwright() as playwright:
        return pathlib.Path(playwright.chromium.executable_path).exists()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip the tests that need Chromium when it is not installed."""
    chromium_tests = [item for item in items if item.get_closest_marker('chromium') is not None]
    if chromium_tests and not _chromium_is_installed():
        for item in chromium_tests:
            item.add_marker(pytest.mark.skip(reason='Chromium is not installed'))
