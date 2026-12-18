# core/image_loader.py
"""Downloads images in background threads and caches them. UI-independent."""
import logging
import queue
import threading
from collections import defaultdict
from typing import Callable, Dict, NamedTuple, Optional

import requests

from cover_fetcher.utils.config import DEFAULT_REQUESTS_HEADERS

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 10
CHUNK_SIZE = 64 * 1024


class _Request(NamedTuple):
    url: str
    on_success: Callable[[bytes], None]
    on_error: Callable[[str], None]
    timeout: float


class ImageLoader:
    """Callbacks run on a loader thread; frontends must hand over to their UI thread themselves."""

    def __init__(self, num_threads: int = 8):
        self._cache: Dict[str, bytes] = {}
        self._requests: "queue.SimpleQueue[Optional[_Request]]" = queue.SimpleQueue()
        self._url_locks: Dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._closed = threading.Event()
        # Daemon threads, so that a stalled download never delays exiting.
        self._threads = [threading.Thread(target=self._run, name=f"ImageLoader-{n}", daemon=True) for n in range(num_threads)]
        for thread in self._threads:
            thread.start()

    def cached(self, url: str) -> Optional[bytes]:
        return self._cache.get(url)

    def add_to_cache(self, url: str, data: bytes) -> None:
        if url and data:
            self._cache[url] = data

    def clear_cache(self) -> None:
        self._cache.clear()

    def load(self, url: str, on_success: Callable[[bytes], None], on_error: Callable[[str], None], timeout: float = 30) -> None:
        """Get the image at `url`. `timeout` is how long the server may stay silent, in seconds."""
        self._requests.put(_Request(url, on_success, on_error, timeout))

    def close(self) -> None:
        """Abandon all requests. No callback starts after this."""
        self._closed.set()
        for _ in self._threads:
            self._requests.put(None)

    def _run(self) -> None:
        with requests.Session() as http:
            http.headers.update(DEFAULT_REQUESTS_HEADERS)
            while (request := self._requests.get()) and not self._closed.is_set():
                try:
                    with self._url_locks[request.url]:  # A simultaneous request for the same image waits for this one
                        data = self._fetch(http, request)
                    callback, result = request.on_success, data
                except Exception as e:
                    logger.error(f"Could not load {request.url}: {e}")
                    callback, result = request.on_error, self._describe(e)
                if self._closed.is_set():
                    return
                try:
                    callback(result)
                except Exception:
                    logger.exception(f"Callback for {request.url} failed")

    def _fetch(self, http: requests.Session, request: _Request) -> bytes:
        if not request.url:
            raise ValueError("No URL provided for image request.")
        if data := self._cache.get(request.url):
            return data
        with http.get(request.url, stream=True, timeout=(min(CONNECT_TIMEOUT_S, request.timeout), request.timeout)) as response:
            response.raise_for_status()
            chunks = []
            for chunk in response.iter_content(CHUNK_SIZE):
                if self._closed.is_set():
                    raise ConnectionAbortedError("Loader closed")
                chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            raise ValueError("The server sent no data.")
        self._cache[request.url] = data
        return data

    @staticmethod
    def _describe(error: Exception) -> str:
        if isinstance(error, requests.HTTPError):
            return f"Server replied: {error.response.status_code} {error.response.reason}"
        if isinstance(error, requests.Timeout):
            return "Operation timed out."
        if isinstance(error, requests.ConnectionError):
            return "Could not connect to the server."
        return str(error)
