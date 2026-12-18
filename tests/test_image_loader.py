import http.server
import queue
import threading
import time

import pytest

from cover_fetcher.core.image_loader import ImageLoader


class Handler(http.server.BaseHTTPRequestHandler):
    hits = []
    release = threading.Event()

    def do_GET(self):
        Handler.hits.append(self.path)
        if "stall" in self.path:
            Handler.release.wait(10)
        body = b"" if "empty" in self.path else b"data"
        self.send_response(404 if "missing" in self.path else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *args):
        pass


@pytest.fixture
def url():
    Handler.hits.clear()
    Handler.release.clear()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    Handler.release.set()
    server.shutdown()


@pytest.fixture
def loader():
    loader = ImageLoader(num_threads=2)
    yield loader
    loader.close()


def load(loader, url, **kwargs):
    results = queue.Queue()
    loader.load(url, lambda data: results.put(("ok", data)), lambda message: results.put(("error", message)), **kwargs)
    return results


def test_loads_then_serves_from_cache(loader, url):
    for _ in range(2):
        assert load(loader, url + "sp%20ace").get(timeout=5) == ("ok", b"data")
    assert len(Handler.hits) == 1
    loader.clear_cache()
    load(loader, url + "sp%20ace").get(timeout=5)
    assert len(Handler.hits) == 2


def test_preloaded_data_is_not_downloaded(loader, url):
    loader.add_to_cache(url + "a", b"mine")
    assert load(loader, url + "a").get(timeout=5) == ("ok", b"mine")
    assert not Handler.hits


@pytest.mark.parametrize("path, message", [("missing", "404"), ("empty", "no data")])
def test_errors(loader, url, path, message):
    status, text = load(loader, url + path).get(timeout=5)
    assert status == "error" and message in text


def test_no_url_and_unreachable_server(loader):
    assert load(loader, "").get(timeout=5)[0] == "error"
    assert load(loader, "http://127.0.0.1:1/x").get(timeout=5) == ("error", "Could not connect to the server.")


def test_timeout(loader, url):
    assert load(loader, url + "stall", timeout=0.2).get(timeout=5) == ("error", "Operation timed out.")


def test_failing_callback_does_not_kill_the_thread(url):
    loader = ImageLoader(num_threads=1)
    loader.load(url, lambda data: 1 / 0, lambda message: None)
    assert load(loader, url).get(timeout=5)[0] == "ok"
    loader.close()


def test_close_does_not_wait_and_silences_callbacks(loader, url):
    results = load(loader, url + "stall")
    while not Handler.hits:
        time.sleep(0.01)
    start = time.monotonic()
    loader.close()
    assert time.monotonic() - start < 0.5
    Handler.release.set()
    with pytest.raises(queue.Empty):
        results.get(timeout=0.5)
