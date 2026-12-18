# core/session.py
"""Runs searches in a background worker process and tracks their results. UI-independent.

A frontend calls `poll()` regularly (e.g. from a timer) and redraws whatever the returned events touched.
"""
import logging
import multiprocessing
import queue
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from cover_fetcher.core.dimensions import MinDimensions
from cover_fetcher.core.service_state import ServiceState
from cover_fetcher.services import worker
from cover_fetcher.utils import helpers
from cover_fetcher.utils.config import DEFAULT_CONFIG

logger = logging.getLogger(__name__)

ServicesConfig = List[Tuple[str, bool]]  # (name, enabled), in display order

SHUTDOWN_TIMEOUT_S = 3


class SessionError(Exception):
    """The background worker could not be started or reached. The message is fit for display."""


def complete_services_config(services: Iterable[Iterable[Any]]) -> ServicesConfig:
    """Normalize a configured service list and append known services missing from it."""
    result = [tuple(s) for s in services]
    known = {name for name, _ in result}
    return result + [tuple(s) for s in DEFAULT_CONFIG["services"] if s[0] not in known]


class SearchSession:
    def __init__(self, services: ServicesConfig, min_dimensions: MinDimensions = MinDimensions()):
        self.services: ServicesConfig = list(services)
        self.min_dimensions = min_dimensions
        self.states: Dict[str, ServiceState] = {}  # enabled services only, in display order
        self.is_searching = False

        self._process: Optional[multiprocessing.Process] = None
        self._commands: Optional[multiprocessing.Queue] = None
        self._events: Optional[multiprocessing.Queue] = None
        self._awaiting_initial_search = False
        self._sync_states()

    # --- Settings ---

    def set_services(self, services: ServicesConfig) -> None:
        """Change which services are enabled and their order. Disabled ones lose their results."""
        self.services = list(services)
        self._sync_states()

    def set_min_dimensions(self, min_dimensions: MinDimensions) -> None:
        self.min_dimensions = min_dimensions
        for state in self.states.values():
            state.min_dimensions = min_dimensions

    def discard_results(self) -> None:
        self.states.clear()
        self._sync_states()

    def _sync_states(self) -> None:
        self.states = {name: self.states.get(name) or ServiceState(name, self.min_dimensions)
                       for name, enabled in self.services if enabled}
        if self.is_searching:
            for state in self.states.values():
                state.start_searching()

    # --- Searching ---

    def start(self, initial_search: Optional[worker.CMD_Search] = None) -> None:
        """Start the worker, optionally with a search to run right away. Raises SessionError."""
        if initial_search:
            self.is_searching = self._awaiting_initial_search = True
            searched = {name for name, enabled in initial_search.active_services_config if enabled}
            for state in self.states.values():
                if state.name in searched:
                    state.start_searching()
        self._start_worker(initial_search)

    def search(self, artist: str, album: str, front_only: bool, batch_size: Optional[int]) -> None:
        """Start a search, replacing the previous one. Raises SessionError."""
        self._awaiting_initial_search = False
        if self.is_searching and self._is_worker_alive:
            self._send(worker.CMD_CancelSearch())
        self.is_searching = False
        if not self._is_worker_alive:
            self._start_worker()
        self._send(worker.CMD_Search(artist=artist, album=album, front_only_setting=front_only,
                                     active_services_config=list(self.services), batch_size=batch_size))
        self.is_searching = True
        self._mark_all_searching()

    def cancel(self) -> None:
        """Cancel the running search. Raises SessionError."""
        self.is_searching = self._awaiting_initial_search = False
        for state in self.states.values():
            state.cancel_requested()
        if self._is_worker_alive:
            self._send(worker.CMD_CancelSearch())

    def load_more(self, service_name: str, batch_size: Optional[int]) -> bool:
        """Request the next batch. Returns False if there is nothing to request. Raises SessionError."""
        state = self.states.get(service_name)
        if not state or not state.can_load_more:
            return False
        self._send(worker.CMD_RequestMore(service_name=service_name, active_services_config=list(self.services),
                                          batch_size=batch_size))
        state.start_loading_more()
        return True

    def _mark_all_searching(self) -> None:
        for state in self.states.values():
            state.reset()
            state.start_searching()

    # --- Events ---

    def poll(self) -> Iterator[Any]:
        """Apply pending worker events one at a time, yielding each after `states` reflects it."""
        while self._events:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                return
            except (EOFError, OSError) as e:
                logger.warning(f"Event queue broken: {e}")
                self._events = None
                return
            self._apply(event)
            yield event

    def _apply(self, event: Any) -> None:
        if isinstance(event, worker.EVT_WorkerReady):
            if self._awaiting_initial_search:
                self._awaiting_initial_search = False
                self._mark_all_searching()
            return
        if isinstance(event, worker.EVT_AllSearchesConcluded):
            self.is_searching = False
            for state in self.states.values():
                state.all_searches_concluded()
            return

        state = self.states.get(getattr(event, "service_name", None))
        if not state:
            return
        if isinstance(event, worker.EVT_ServiceAlbumSearchSucceeded):
            state.album_search_succeeded(event.num_candidates)
        elif isinstance(event, worker.EVT_PotentialImageFound):
            state.add_image(event.potential_image)
        elif isinstance(event, worker.EVT_ImageResolved):
            if not state.resolve_image(event.image_result):
                logger.warning(f"{state.name}: resolved an unknown image {event.image_result.full_image_url}")
        elif isinstance(event, worker.EVT_ServiceBatchSucceeded):
            state.batch_finished(has_more=event.has_more)
        elif isinstance(event, worker.EVT_ServiceBatchCancelled):
            state.batch_finished(cancelled=True)
        elif isinstance(event, worker.EVT_ServiceBatchErrored):
            state.batch_finished(error=event.error_message)

    # --- Worker process ---

    @property
    def _is_worker_alive(self) -> bool:
        return self._process is not None and self._process.is_alive()

    def _start_worker(self, initial_search: Optional[worker.CMD_Search] = None) -> None:
        self._close_queues()
        self._commands, self._events = multiprocessing.Queue(), multiprocessing.Queue()
        args = (self._commands, self._events, initial_search, helpers.EFFECTIVE_LOG_LEVEL, helpers.EFFECTIVE_LOG_FILE_PATH,
                helpers.EFFECTIVE_LOG_TO_CONSOLE)
        try:
            self._process = multiprocessing.Process(target=worker.worker_process_main, args=args, daemon=True)
            self._process.start()
        except Exception as e:
            logger.error(f"Failed to start worker process: {e}", exc_info=True)
            self._process = None
            self.is_searching = self._awaiting_initial_search = False
            self._close_queues()
            raise SessionError(f"Failed to start background services: {e}") from e
        logger.info(f"Worker process started with PID {self._process.pid}")

    def _send(self, command: Any) -> None:
        if not self._is_worker_alive or not self._commands:
            raise SessionError("The background service is not running.")
        try:
            self._commands.put_nowait(command)
        except Exception as e:
            logger.error(f"Failed to send {type(command).__name__}: {e}")
            raise SessionError(f"Could not send command to background service: {e}") from e

    def _close_queues(self) -> None:
        for q in (self._commands, self._events):
            if q:
                q.close()
        self._commands = self._events = None

    def close(self) -> None:
        """Stop the worker. The session must not be used afterwards."""
        process, self._process = self._process, None
        if process and process.is_alive():
            process.terminate()
            process.join(timeout=SHUTDOWN_TIMEOUT_S)
            if process.is_alive():
                logger.warning(f"Worker {process.pid} did not terminate in time.")
        self._close_queues()
