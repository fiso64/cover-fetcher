# services/image_fetcher.py
"""Qt access to core.image_loader.ImageLoader."""
import logging
from typing import Optional, Set, Tuple

from PySide6.QtCore import QObject, Signal, Slot, QMetaObject, Q_ARG, QByteArray, Qt
import shiboken6

from cover_fetcher.core.image_loader import ImageLoader

logger = logging.getLogger(__name__)

class ImageFetcher(QObject):
    """Lives in the main thread; call its slots from other threads via queued connections."""

    _finished = Signal(object, object, str) # request key, data or None, error message

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._loader = ImageLoader()
        self._active: Set[Tuple[str, QObject, str, str]] = set() # (url, receiver, success slot, error slot)
        self._finished.connect(self._deliver, Qt.QueuedConnection) # Emitted from loader threads

    @Slot(str, QByteArray)
    def prime_cache_slot(self, url: str, data: QByteArray) -> None:
        self._loader.add_to_cache(url, data.data())

    @Slot()
    def clear_cache_slot(self) -> None:
        self._loader.clear_cache()

    @Slot(str, QObject, str, str, int)
    def request_image_data(self, url: str, receiver: QObject, success_slot_name: str, error_slot_name: str, timeout_sec: int = 30):
        """
        Asynchronously requests image data. One of the named slots on the receiver is then invoked with Qt.QueuedConnection.
        Success slot signature: your_slot_name(str url, QByteArray image_data)
        Error slot signature:   your_slot_name(str url, str error_message)
        """
        key = (url, receiver, success_slot_name, error_slot_name)
        if key in self._active:
            logger.info(f"[ImageFetcher] Identical request for {url} already in progress. Ignoring.")
            return
        self._active.add(key)
        self._loader.load(url,
                          on_success=lambda data: self._finished.emit(key, data, ""),
                          on_error=lambda message: self._finished.emit(key, None, message),
                          timeout=timeout_sec)

    def _deliver(self, key: Tuple[str, QObject, str, str], data: Optional[bytes], error_message: str):
        self._active.discard(key)
        url, receiver, success_slot_name, error_slot_name = key
        if not shiboken6.isValid(receiver):
            logger.debug(f"[ImageFetcher] Receiver for {url} is gone. Discarding result.")
        elif data is not None:
            QMetaObject.invokeMethod(receiver, success_slot_name, Qt.QueuedConnection, Q_ARG(str, url), Q_ARG(QByteArray, QByteArray(data)))
        else:
            QMetaObject.invokeMethod(receiver, error_slot_name, Qt.QueuedConnection, Q_ARG(str, url), Q_ARG(str, error_message))

    def close(self) -> None:
        self._loader.close()

class ImageFetcherWorker(QObject):
    image_data_ready = Signal(QByteArray)
    error_occurred = Signal(str)

    def __init__(self, image_url: str, image_fetcher: ImageFetcher, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.image_url = image_url
        self.image_fetcher = image_fetcher
        self._is_cancelled = False 

    @Slot()
    def run(self):
        if self._is_cancelled: # Check early if cancelled before even requesting
            # self.error_occurred.emit("Fetch cancelled.") # No request made yet, could just return
            logger.debug(f"[ImageFetcherWorker] Run called on cancelled worker for {self.image_url}")
            return

        try:
            if not self.image_url:
                # Emit error and return, as request cannot be made.
                self.error_occurred.emit("Full image URL is empty.")
                return
            if not self.image_fetcher:
                # Emit error and return.
                self.error_occurred.emit("Image fetcher service not available.")
                return

            logger.debug(f"[ImageFetcherWorker] Requesting image data for {self.image_url} via ImageFetcher.")
            QMetaObject.invokeMethod(
                self.image_fetcher,
                "request_image_data",
                Qt.QueuedConnection,
                Q_ARG(str, self.image_url),
                Q_ARG(QObject, self),
                Q_ARG(str, "on_fetcher_data_ready"),
                Q_ARG(str, "on_fetcher_error"),
                Q_ARG(int, 60)  # Timeout for full image view, e.g., 60 seconds
            )
        except Exception as e: # Catch issues invoking the method, though rare
            logger.error(f"[ImageFetcherWorker] Unexpected error during request_image_data invocation for ({self.image_url}): {e}", exc_info=True)
            if not self._is_cancelled:
                self.error_occurred.emit(f"An unexpected error occurred initiating image fetch: {str(e)}")

    def cancel(self): 
        self._is_cancelled = True

    @Slot(str, QByteArray)
    def on_fetcher_data_ready(self, url: str, image_data_qba: QByteArray):
        if self._is_cancelled:
            logger.debug(f"[ImageFetcherWorker] Data ready for {url}, but worker is cancelled.")
            return
        if url != self.image_url:
            logger.warning(f"[ImageFetcherWorker] Data ready for unexpected URL {url} (expected {self.image_url}). Ignoring.")
            return

        logger.debug(f"[ImageFetcherWorker] Image data received for {self.image_url}.")
        self.image_data_ready.emit(image_data_qba)

    @Slot(str, str)
    def on_fetcher_error(self, url: str, error_message: str):
        if self._is_cancelled:
            logger.debug(f"[ImageFetcherWorker] Error for {url}, but worker is cancelled: {error_message}")
            return
        if url != self.image_url:
            logger.warning(f"[ImageFetcherWorker] Error for unexpected URL {url} (expected {self.image_url}): {error_message}. Ignoring.")
            return

        logger.error(f"[ImageFetcherWorker] ImageFetcher reported error for {self.image_url}: {error_message}")
        self.error_occurred.emit(f"Failed to load image data: {error_message} (URL: {self.image_url})")
        