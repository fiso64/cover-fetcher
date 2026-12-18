import multiprocessing
import queue

import pytest

from cover_fetcher.core.dimensions import MinDimensions
from cover_fetcher.core.service_state import Phase
from cover_fetcher.core.session import SearchSession, SessionError, complete_services_config
from cover_fetcher.services import worker as w
from cover_fetcher.services.models import AlbumCandidate, ImageResult, PotentialImage


class FakeProcess:
    """Stands in for the worker; tests read its commands and write its events."""
    current = None
    fail = False

    def __init__(self, target, args, daemon):
        self.commands, self.events, self.initial_search = args[:3]
        self.pid, self.alive = 1, False

    def start(self):
        if FakeProcess.fail:
            raise OSError("no process for you")
        self.alive, FakeProcess.current = True, self

    def is_alive(self):
        return self.alive

    def terminate(self):
        self.alive = False

    def join(self, timeout=None):
        pass

    def sent(self):
        result = []
        while not self.commands.empty():
            result.append(self.commands.get())
        return result


class FakeQueue(queue.Queue):
    def close(self):
        pass


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(multiprocessing, "Process", FakeProcess)
    monkeypatch.setattr(multiprocessing, "Queue", FakeQueue)
    monkeypatch.setattr(FakeProcess, "fail", False)
    return SearchSession([("A", True), ("B", False), ("C", True)])


def deliver(session, *events):
    for event in events:
        FakeProcess.current.events.put(event)
    return list(session.poll())


def potential(n="1"):
    return PotentialImage(identifier=n, thumbnail_url="", full_image_url="", source_candidate=AlbumCandidate("id", source_service="A"))


def test_complete_services_config_appends_missing_services():
    config = complete_services_config([["Bandcamp", False]])
    assert config[0] == ("Bandcamp", False)
    assert len(config) == len({name for name, _ in config}) > 1


def test_full_search(session):
    session.start()
    session.search("artist", "album", True, 5)
    [command] = FakeProcess.current.sent()
    assert (command.artist, command.album, command.batch_size) == ("artist", "album", 5)
    assert session.is_searching and session.states["A"].phase is Phase.SEARCHING

    image = potential()
    deliver(session, w.EVT_WorkerReady(), w.EVT_ServiceAlbumSearchSucceeded("A", 1), w.EVT_PotentialImageFound("A", image),
            w.EVT_ImageResolved("A", ImageResult.from_potential_image(image, 10, 10)), w.EVT_ServiceBatchSucceeded("A", True),
            w.EVT_ServiceBatchErrored("C", "Error: x"), w.EVT_AllSearchesConcluded())
    assert not session.is_searching
    assert session.states["A"].status_text == "Images available (1 visible)"
    assert session.states["C"].is_error


def test_poll_yields_each_event_right_after_applying_it(session):
    session.start()
    for n in "12":
        FakeProcess.current.events.put(w.EVT_PotentialImageFound("A", potential(n)))
    assert [len(session.states["A"].images) for _ in session.poll()] == [1, 2]


def test_events_of_disabled_services_do_not_break_anything(session):
    session.start()
    assert len(deliver(session, w.EVT_PotentialImageFound("B", potential()))) == 1


def test_new_search_replaces_running_one(session):
    session.start()
    session.search("", "one", True, None)
    deliver(session, w.EVT_PotentialImageFound("A", potential()))
    session.search("", "two", True, None)
    assert [type(c) for c in FakeProcess.current.sent()] == [w.CMD_Search, w.CMD_CancelSearch, w.CMD_Search]
    assert not session.states["A"].images


def test_dead_worker_is_restarted_on_search(session):
    session.start()
    dead = FakeProcess.current
    dead.alive = False
    session.search("", "album", True, None)
    assert FakeProcess.current is not dead and session.is_searching


def test_failing_to_start_raises_and_leaves_session_idle(session, monkeypatch):
    monkeypatch.setattr(FakeProcess, "fail", True)
    with pytest.raises(SessionError):
        session.search("", "album", True, None)
    assert not session.is_searching


def test_load_more(session):
    session.start()
    assert not session.load_more("A", 5)
    deliver(session, w.EVT_PotentialImageFound("A", potential()), w.EVT_ServiceBatchSucceeded("A", True))
    assert session.load_more("A", 5) and session.states["A"].is_loading_more
    assert not session.load_more("A", 5), "already loading"
    assert len(FakeProcess.current.sent()) == 1


def test_load_more_with_dead_worker_does_not_get_stuck(session):
    session.start()
    deliver(session, w.EVT_PotentialImageFound("A", potential()), w.EVT_ServiceBatchSucceeded("A", True))
    FakeProcess.current.alive = False
    with pytest.raises(SessionError):
        session.load_more("A", 5)
    assert session.states["A"].can_load_more


def test_changing_services_keeps_results_and_order(session):
    session.start()
    deliver(session, w.EVT_PotentialImageFound("A", potential()))
    session.set_services([("B", True), ("A", True), ("C", False)])
    assert list(session.states) == ["B", "A"]
    assert session.states["A"].images


def test_filter_applies_to_existing_and_future_states(session):
    dims = MinDimensions(100)
    session.set_min_dimensions(dims)
    session.set_services([("A", True), ("B", True)])
    assert {s.min_dimensions for s in session.states.values()} == {dims}


def test_initial_search(session):
    search = w.CMD_Search("a", "b", True, [("A", True), ("C", False)])
    session.start(search)
    assert FakeProcess.current.initial_search is search and session.is_searching
    assert session.states["A"].phase is Phase.SEARCHING
    deliver(session, w.EVT_WorkerReady())
    assert session.is_searching


def test_cancel_and_close(session):
    session.start()
    session.search("", "album", True, None)
    session.cancel()
    assert not session.is_searching and session.states["A"].status_text == "Search cancelled."
    process = FakeProcess.current
    session.close()
    assert not process.alive and list(session.poll()) == []
