import pytest

from cover_fetcher.core.dimensions import MinDimensions
from cover_fetcher.core.service_state import Phase, ServiceState
from cover_fetcher.services.models import AlbumCandidate, ImageResult, PotentialImage


def potential(n):
    return PotentialImage(identifier=n, thumbnail_url="t", full_image_url="f",
                          source_candidate=AlbumCandidate("id", source_service="svc"))


def resolved(n, w, h):
    return ImageResult.from_potential_image(potential(n), w, h)


@pytest.fixture
def state():
    s = ServiceState("svc")
    s.start_searching()
    return s


def with_images(state, *sizes):
    state.album_search_succeeded(1)
    for n, size in enumerate(sizes):
        state.add_image(potential(n))
        if size:
            state.resolve_image(resolved(n, *size))
    return state


def test_normal_progression(state):
    assert (state.status_text, state.is_busy) == ("Searching...", True)
    state.album_search_succeeded(2)
    assert state.status_text == "Found 2 candidates. Fetching images..."
    state.add_image(potential(0))
    assert state.status_text == "Displaying images... (1 visible)"
    state.batch_finished(has_more=True)
    assert (state.status_text, state.is_busy, state.can_load_more) == ("Images available (1 visible)", False, True)


def test_album_not_found(state):
    state.album_search_succeeded(0)
    assert (state.status_text, state.is_busy, state.can_load_more) == ("Album not found.", False, False)


def test_load_more_cycle(state):
    with_images(state, (1, 1)).batch_finished(has_more=True)
    state.start_loading_more()
    assert state.is_busy and not state.can_load_more
    state.add_image(potential(9))
    state.batch_finished(has_more=False)
    assert not state.is_busy and not state.can_load_more


def test_filter_counts_follow_the_filter(state):
    with_images(state, (500, 500), (100, 100), None)
    state.min_dimensions = MinDimensions(300)
    assert state.counts == (1, 1, 1)
    assert [i.potential.identifier for i in state.visible_images] == [0]
    assert state.status_text == "Displaying images... (1 visible, 1 pending, 1 filtered)"
    state.min_dimensions = MinDimensions()
    assert state.counts == (3, 0, 0)


def test_duplicate_image_is_counted_once(state):
    with_images(state, None)
    assert not state.add_image(potential(0))
    assert state.counts.visible == 1


def test_image_with_invalid_dimensions_stays_pending(state):
    with_images(state, (0, 0))
    state.min_dimensions = MinDimensions(1)
    assert state.counts.pending == 1


def test_resolving_unknown_image_is_ignored(state):
    assert not state.resolve_image(resolved("nope", 1, 1))
    assert not state.images


@pytest.mark.parametrize("sizes, message", [((), "Search cancelled."), ((None,), "Batch cancelled. (1 visible)")])
def test_cancelled_batch(state, sizes, message):
    with_images(state, *sizes).batch_finished(has_more=True, cancelled=True)
    assert state.status_text == message
    assert not state.can_load_more


def test_error_hides_counts(state):
    with_images(state, None).batch_finished(error="Error: boom")
    assert state.is_error and state.status_text == "Error: boom"


def test_cancel_request_only_ends_services_still_searching(state):
    other = with_images(ServiceState("other"), None)
    for s in (state, other):
        s.cancel_requested()
    assert state.status_text == "Search cancelled."
    assert other.phase is Phase.DISPLAYING


def test_concluded_settles_waiting_services(state):
    state.all_searches_concluded()
    assert state.status_text == "No images found."


def test_reset(state):
    with_images(state, (1, 1)).batch_finished(has_more=True)
    state.reset()
    assert state == ServiceState("svc")
