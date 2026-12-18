"""Runs the terminal interface without a terminal, a worker or the network."""
import asyncio
import io
import pathlib
import queue

import pytest
from PIL import Image

pytest.importorskip("textual")
pytest.importorskip("textual_image")

from textual._ansi_sequences import ANSI_SEQUENCES_KEYS
from textual._xterm_parser import XTermParser

from cover_fetcher.core.image_loader import ImageLoader
from cover_fetcher.core.session import SearchSession
from cover_fetcher.services import worker
from cover_fetcher.services.models import AlbumCandidate, ImageResult, PotentialImage
from cover_fetcher.tui import app as tui_app
from cover_fetcher.tui import inputs
from cover_fetcher.tui.app import CoverFetcherApp
from cover_fetcher.tui.results import MoreTile, Tile
from cover_fetcher.tui.screens import Help, SavePrompt, Settings, Viewer
from cover_fetcher.tui.widgets import ArrangeButton

SIZE = (102, 34)
SERVICES = [("iTunes", True), ("Lidarr", True), ("Bandcamp", True), ("VGMdb", False)]


class FakeSession(SearchSession):
    """Instead of a worker, the test sends the events."""

    def __init__(self, services=SERVICES, **kwargs):
        super().__init__(list(services), **kwargs)
        self.commands = []

    def _start_worker(self, initial_search=None):
        self._events = queue.Queue()

    @property
    def _is_worker_alive(self):
        return self._events is not None

    def _send(self, command):
        self.commands.append(command)

    def emit(self, *events):
        for event in events:
            self._events.put(event)

    def find(self, service, count, first=0, size=1000, has_more=False, front=True):
        """The service finds covers and knows their sizes."""
        candidate = AlbumCandidate(identifier=service, album_name="Album", artist_name="Artist", source_service=service)
        for n in range(first, first + count):
            url = f"http://x/{service}/{n}.jpg"
            potential = PotentialImage(identifier=url, thumbnail_url=url.replace(".jpg", "-small.jpg"), full_image_url=url,
                                       source_candidate=candidate, is_front=front, original_type=None if front else "Back")
            self.emit(worker.EVT_PotentialImageFound(service, potential),
                      worker.EVT_ImageResolved(service, ImageResult.from_potential_image(potential, size + n, size + n)))
        self.emit(worker.EVT_ServiceBatchSucceeded(service, has_more))


def some_jpeg():
    data = io.BytesIO()
    Image.new("RGB", (60, 60), "red").save(data, "JPEG")
    return data.getvalue()


@pytest.fixture(autouse=True)
def environment(monkeypatch, tmp_path):
    saved_settings = {}
    monkeypatch.setattr(tui_app, "save_user_config", lambda: True)
    monkeypatch.setattr(tui_app, "USER_CONFIG", saved_settings)
    monkeypatch.setattr(ImageLoader, "_fetch", lambda self, http, request: self._cache.setdefault(request.url, some_jpeg()))
    return saved_settings


def run(test, tmp_path, size=SIZE, search=True, config=None, session=None):
    """Runs `await test(pilot, app, session)` on an app that has already searched."""
    async def main():
        fake = session or FakeSession()
        initial = worker.CMD_Search("Artist", "Album", True, SERVICES, 5) if search else None
        fake.start(initial)
        app = CoverFetcherApp({"default_output_dir": str(tmp_path), "default_filename": "{type}", **(config or {})}, fake, initial)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await test(pilot, app, fake)
        return app
    return asyncio.run(main())


async def settle(pilot):
    """Waits until events have arrived and the layout has followed."""
    for _ in range(3):
        await pilot.pause(tui_app.POLL_INTERVAL_S * 1.5)


def selected(app):
    selection = app.results.selection
    if not selection:
        return None
    if isinstance(selection.tile, MoreTile):
        return selection.section.state.name, "more"
    return selection.section.state.name, int(pathlib.Path(selection.image.potential.full_image_url).stem)


def test_arrows_reach_everything(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 4)
        session.find("Lidarr", 1)
        session.find("Bandcamp", 3)
        await settle(pilot)
        assert app.results._columns == 3
        assert selected(app) == ("iTunes", 0)
        path = []
        for key in ("right", "right", "down", "down", "down", "up", "up", "up"):
            await pilot.press(key)
            path.append(selected(app))
        # Column 2 is remembered through the shorter rows
        assert path == [("iTunes", 1), ("iTunes", 2), ("iTunes", 3), ("Lidarr", 0), ("Bandcamp", 2),
                        ("Lidarr", 0), ("iTunes", 3), ("iTunes", 2)]
        await pilot.press("up")
        assert app.focused is app.source_bar
        await pilot.press("up")
        assert app.focused.id == "album"
        await pilot.press("down", "down")
        assert app.focused is app.results
        await pilot.press("end")
        assert selected(app) == ("Bandcamp", 2)
    run(test, tmp_path)


def test_selected_cover_is_always_visible(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 20)
        session.find("Lidarr", 20)
        await settle(pilot)
        for key in ["down"] * 14 + ["up"] * 14 + ["pagedown"] * 3 + ["minus", "plus", "plus"]:
            await pilot.press(key)
            await pilot.pause()
            assert app.results.region.contains_region(app.results.selection.tile.region), key
        await pilot.resize_terminal(60, 20)
        await settle(pilot)
        assert app.results.region.contains_region(app.results.selection.tile.region)
    run(test, tmp_path)


def test_covers_arriving_above_dont_move_the_selected_one(tmp_path):
    async def test(pilot, app, session):
        session.find("Bandcamp", 12)
        await settle(pilot)
        await pilot.press("down", "down")
        await settle(pilot)
        before, row = selected(app), app.results.selection.tile.region.y
        session.find("iTunes", 5)
        await settle(pilot)
        assert (selected(app), app.results.selection.tile.region.y) == (before, row)
    run(test, tmp_path)


def test_sizes_are_shown_below_covers(tmp_path):
    def captions(app):
        return [str(tile.query_one(".caption").content) for tile in app.results.query(Tile)]

    async def test(pilot, app, session):
        session.find("iTunes", 1, size=700)  # Size known from the start
        session.find("Lidarr", 1, size=800, front=False)
        session.find("Bandcamp", 1)
        late = [session._events.get() for _ in range(session._events.qsize())]
        session.emit(*late[:-2])
        await settle(pilot)
        assert captions(app) == ["700 × 700", "800×800 Back", "…"]
        session.emit(*late[-2:])
        await settle(pilot)
        assert captions(app)[2] == "1000 × 1000"
    run(test, tmp_path)


def test_first_cover_is_selected_until_the_user_moves(tmp_path):
    async def test(pilot, app, session):
        session.find("Bandcamp", 2)
        await settle(pilot)
        assert selected(app) == ("Bandcamp", 0)
        session.find("iTunes", 2)
        await settle(pilot)
        assert selected(app) == ("iTunes", 0)
    run(test, tmp_path)


def test_load_more_continues_at_the_first_new_cover(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 2, has_more=True)
        await settle(pilot)
        await pilot.press("end")
        assert selected(app) == ("iTunes", "more")
        await pilot.press("enter")
        assert isinstance(session.commands[-1], worker.CMD_RequestMore)
        session.find("iTunes", 2, first=2)
        await settle(pilot)
        assert selected(app) == ("iTunes", 2)
    run(test, tmp_path)


def test_minimum_size_filters_while_typing(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 1, size=500)
        session.find("Lidarr", 1, size=1500)
        await settle(pilot)
        app.search_bar.query_one("#min-size").focus()
        await pilot.press(*"1000")
        await settle(pilot)
        assert selected(app) == ("Lidarr", 0)
        assert [tile.display for tile in app.results.query(Tile)] == [False, True]
        await pilot.press("x", "x")  # Invalid: keeps the last valid filter
        assert app.search_bar.query_one("#min-size").has_class("-invalid")
        await pilot.press("ctrl+u", "enter")
        await settle(pilot)
        assert app.focused is app.source_bar
        assert all(tile.display for tile in app.results.query(Tile))
    run(test, tmp_path)


def test_save_asks_for_the_path(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 1)
        await settle(pilot)
        await pilot.press("s")
        assert isinstance(app.screen, SavePrompt)
        await pilot.press("escape")
        assert not list(tmp_path.iterdir())
        await pilot.press("s", "ctrl+u", *f"{tmp_path}/new/front.jpg", "enter")
        await settle(pilot)
        assert app.saved_paths == [tmp_path / "new" / "front.jpg"]
        assert (tmp_path / "new" / "front.jpg").read_bytes() == some_jpeg()
    run(test, tmp_path)


def test_end_of_a_long_path_is_visible(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 1)
        await settle(pilot)
        await pilot.press("s")
        await settle(pilot)
        field = app.focused
        assert field.cursor_position == len(field.value) > field.size.width
        assert field.scroll_offset.x + field.size.width > len(field.value)
        await pilot.press("home")
        assert field.scroll_offset.x == 0
    run(test, tmp_path, config={"default_output_dir": str(tmp_path / ("long" * 30))})


def test_long_text_is_shown_from_the_start_unless_focused(tmp_path):
    async def test(pilot, app, session):
        field = app.search_bar.query_one("#album")
        field.value = "word " * 20
        app.results.focus()
        await settle(pilot)
        assert field.scroll_offset.x == 0
        await pilot.click(field, offset=(3, 1))
        await settle(pilot)
        assert field.cursor_position == 2 and field.scroll_offset.x == 0
        await pilot.press("end")
        assert field.scroll_offset.x > 0
    run(test, tmp_path)


@pytest.mark.parametrize("keys, value, cursor", [
    (["alt+left"], "~/My Music/Cover.jpg", 17),
    (["alt+left", "ctrl+left"], "~/My Music/Cover.jpg", 11),
    (["home", "alt+right", "ctrl+right"], "~/My Music/Cover.jpg", 5),
    (["alt+backspace"], "~/My Music/Cover.", 17),
    (["ctrl+backspace", "alt+backspace"], "~/My Music/", 11),
    (["alt+left", "alt+left", "alt+backspace"], "~/My Cover.jpg", 5),
    (["alt+left", "alt+left", "alt+delete"], "~/My Music/jpg", 11),
    (["alt+shift+left", "backspace"], "~/My Music/Cover.", 17),
    (["ctrl+shift+left", "backspace"], "~/My Music/Cover.", 17),
])
def test_editing_by_words(tmp_path, keys, value, cursor):
    async def test(pilot, app, session):
        session.find("iTunes", 1)
        await settle(pilot)
        await pilot.press("s")
        app.focused.value = "~/My Music/Cover.jpg"
        await pilot.press("end", *keys)
        assert isinstance(app.screen, SavePrompt)
        assert (app.focused.value, app.focused.cursor_position) == (value, cursor)
    run(test, tmp_path)


@pytest.mark.parametrize("sequence, key", [
    ("\x1b[1;3D", "alt+left"), ("\x1b[1;5D", "ctrl+left"), ("\x1bb", "ctrl+left"),
    ("\x1b\x7f", "ctrl+w"), ("\x08", "ctrl+w"), ("\x7f", "backspace"),
])
def test_word_keys_in_older_terminals(monkeypatch, sequence, key):
    monkeypatch.setitem(ANSI_SEQUENCES_KEYS, "\x08", None)  # Restored afterwards
    monkeypatch.setattr(inputs, "_backspace_sends_delete", lambda: True)
    inputs.fix_ctrl_backspace()
    assert [event.key for event in XTermParser().feed(sequence)] == [key]


def test_save_without_asking_then_exit(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 1)
        await settle(pilot)
        await pilot.press("s")
        await settle(pilot)
    app = run(test, tmp_path, config={"no_save_prompt": True, "exit_on_download": True})
    assert app.saved_paths == [tmp_path / "Cover.jpg"]
    assert not app.is_running


def test_failed_save_is_reported(tmp_path):
    (tmp_path / "file").write_text("")

    async def test(pilot, app, session):
        session.find("iTunes", 1)
        await settle(pilot)
        await pilot.press("s")
        await settle(pilot)
        assert [n.title for n in app._notifications] == ["Could not save"]
    run(test, tmp_path, config={"no_save_prompt": True, "default_output_dir": str(tmp_path / "file")})


def test_mouse(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 3)
        await settle(pilot)
        second = list(app.results.query(Tile))[1]
        await pilot.click(second)
        await pilot.pause(0.5)
        assert selected(app) == ("iTunes", 1) and len(app.screen_stack) == 1
        await pilot.click(second)
        await pilot.pause(0.5)
        assert isinstance(app.screen, Viewer)
        await pilot.press("escape")
        await pilot.click(second, times=2)
        await pilot.pause(0.5)
        assert isinstance(app.screen, SavePrompt)
    run(test, tmp_path)


def test_viewer_steps_through_covers_of_all_sources(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 1, has_more=True)
        session.find("Lidarr", 1)
        await settle(pilot)
        await pilot.press("enter")
        assert isinstance(app.screen, Viewer)
        await pilot.press("right")
        assert selected(app) == ("Lidarr", 0)
        await pilot.press("right", "left", "left")
        assert selected(app) == ("iTunes", 0)
        await pilot.press("enter")
        assert len(app.screen_stack) == 1
    run(test, tmp_path)


def test_viewer_goes_up_and_down_between_sources(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 3, has_more=True)
        session.find("Bandcamp", 3)  # Nothing from Lidarr, which is in between
        await settle(pilot)
        await pilot.press("right", "enter")
        path = []
        for key in ("down", "right", "down", "up", "up"):
            await pilot.press(key)
            path.append(selected(app))
            assert app.screen._image is app.results.selection.image
        assert path == [("Bandcamp", 0), ("Bandcamp", 1), ("Bandcamp", 1), ("iTunes", 0), ("iTunes", 0)]
    run(test, tmp_path)


def test_new_search(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 3)
        await settle(pilot)
        await pilot.press("slash", *"New", "enter")
        await settle(pilot)
        search = next(c for c in reversed(session.commands) if isinstance(c, worker.CMD_Search))
        assert (search.artist, search.album) == ("Artist", "New")
        assert not app.results.query(Tile) and app.focused is app.results
        session.find("Lidarr", 1)
        await settle(pilot)
        assert selected(app) == ("Lidarr", 0)
    run(test, tmp_path)


def test_starting_without_a_search(tmp_path):
    async def test(pilot, app, session):
        assert app.focused.id == "artist"
        await pilot.press(*"qr/", "enter")  # Letters are just text here
        assert app.focused.id == "album" and app.search_bar.artist == "qr/"
        await pilot.press("enter")
        assert not session.commands  # An album is needed
        await pilot.press("a", "enter")
        assert isinstance(session.commands[-1], worker.CMD_Search)
        assert app.focused is app.results
    run(test, tmp_path, search=False)


def test_sources_can_be_switched_and_moved(tmp_path, environment):
    async def test(pilot, app, session):
        session.find("iTunes", 1)
        session.find("Lidarr", 1)
        await settle(pilot)
        await pilot.press("1")
        await settle(pilot)
        assert list(session.states) == ["Lidarr", "Bandcamp"] and selected(app) == ("Lidarr", 0)
        app.source_bar.focus()
        await pilot.press("right", "right", "shift+left", "space")
        assert environment["services"] == [["iTunes", False], ["Bandcamp", False], ["Lidarr", True], ["VGMdb", False]]
    run(test, tmp_path)


def test_sources_with_the_mouse(tmp_path, environment):
    def names():
        return [name for name, _ in environment["services"]]

    async def test(pilot, app, session):
        bar = app.source_bar  # " ● iTunes  ● Lidarr  ● Bandcamp  ○ VGMdb "
        await pilot.click(bar, offset=(3, 0))
        assert dict(environment["services"])["iTunes"] is False
        assert app.focused is app.results  # No highlight, and the keys still belong to the covers
        await pilot.mouse_down(bar, offset=(3, 0))
        await pilot.hover(bar, offset=(5, 0))  # A shaky hand isn't a drag
        await pilot.mouse_up(bar, offset=(5, 0))
        assert dict(environment["services"])["iTunes"] is True
        await pilot.mouse_down(bar, offset=(3, 0))
        await pilot.hover(bar, offset=(28, 0))
        await pilot.mouse_up(bar, offset=(28, 0))
        assert names()[0] == "iTunes"  # They only move after a click on the button
        await pilot.click(ArrangeButton)
        assert bar.is_arranging
        await pilot.click(bar, offset=(3, 0))
        assert dict(environment["services"])["iTunes"] is True  # And can't be switched by accident meanwhile
        await pilot.mouse_down(bar, offset=(3, 0))
        for x in (12, 17, 25, 28):
            await pilot.hover(bar, offset=(x, 0))
        assert names()[0] == "iTunes"  # Only applied on release
        await pilot.mouse_up(bar, offset=(28, 0))
        assert names() == ["Lidarr", "Bandcamp", "iTunes", "VGMdb"]
        assert dict(environment["services"])["iTunes"] is True
        assert list(session.states) == ["Lidarr", "Bandcamp", "iTunes"]
        await pilot.mouse_down(bar, offset=(25, 0))
        await pilot.hover(bar, offset=(0, 0))
        await pilot.hover(bar, offset=(25, 0))  # And back again
        await pilot.mouse_up(bar, offset=(25, 0))
        assert names() == ["Lidarr", "Bandcamp", "iTunes", "VGMdb"] and environment["services"][2][1]
        await pilot.press("escape")
        assert not bar.is_arranging
        await pilot.click(bar, offset=(3, 0))
        assert dict(environment["services"])["Lidarr"] is False
    run(test, tmp_path)


def test_selected_text_can_be_copied(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 1)
        await settle(pilot)
        await pilot.mouse_down("#selected-text", offset=(0, 0))
        await pilot.hover("#selected-text", offset=(3, 0))
        await pilot.hover("#selected-text", offset=(5, 0))
        await pilot.mouse_up("#selected-text", offset=(5, 0))
        assert len(app.screen_stack) == 1
        await pilot.press("ctrl+c")
        assert app.clipboard == "Album" and app.is_running
        app.search_bar.query_one("#artist").focus()
        await pilot.press("shift+home", "ctrl+c")
        assert app.clipboard == "Artist"
        await pilot.click(app.results.query(Tile).first(), times=2)  # Saves, and must not select text
        await pilot.press("escape")
        assert not app.screen.get_selected_text()
        app.results.focus()
        await pilot.press("ctrl+c")
        assert app._exit
    run(test, tmp_path)


def test_settings(tmp_path, environment):
    async def test(pilot, app, session):
        session.find("iTunes", 1)
        await settle(pilot)
        await pilot.press("comma")
        assert isinstance(app.screen, Settings)
        await pilot.press("down", "down", "space", "down", "down", "ctrl+u", "x", "enter")
        assert isinstance(app.screen, Settings)  # "x" is no number
        await pilot.press("ctrl+u", "7", "enter")
        assert environment == {"no_save_prompt": True, "batch_size": 7}
        await pilot.press("question_mark")
        assert isinstance(app.screen, Help)
        await pilot.press("q")
        assert app.is_running and len(app.screen_stack) == 1
    run(test, tmp_path)


def test_unknown_dimensions_are_taken_from_the_loaded_image(tmp_path):
    async def test(pilot, app, session):
        session.find("iTunes", 1)
        events = [session._events.get() for _ in range(3)]
        session.emit(events[0], events[2])  # Not the one with the dimensions
        await settle(pilot)
        await pilot.pause(0.7)
        assert session.states["iTunes"].visible_images[0].resolved.full_width == 60
    run(test, tmp_path)


@pytest.mark.parametrize("size", [(102, 34), (60, 20), (30, 10), (200, 60)])
def test_odd_sizes(tmp_path, size):
    async def test(pilot, app, session):
        session.find("iTunes", 7, has_more=True)
        session.emit(worker.EVT_ServiceBatchErrored("Lidarr", "Error during initial search phase: [b]Broken[/"))
        await settle(pilot)
        await pilot.press("down", "enter", "right", "escape", "s", "escape", "comma", "escape")
        assert len(app.screen_stack) == 1
    run(test, tmp_path, size=size)
