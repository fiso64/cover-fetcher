"""The search bar, the source bar and the side panel."""
import pathlib
from dataclasses import dataclass
from typing import List, Optional, Tuple

from PIL import Image
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import Input, Label, Static

from cover_fetcher.core.dimensions import MinDimensions, parse_min_dimensions
from cover_fetcher.core.image_loader import ImageLoader
from cover_fetcher.core.service_state import ServiceImage
from cover_fetcher.core.session import ServicesConfig
from cover_fetcher.tui import terminal, text
from cover_fetcher.tui.images import Art
from cover_fetcher.tui.inputs import TextInput

HANDLE = "⠿"
FULL_IMAGE_DELAY_S = 0.4  # Not while the user is just passing by


class Toggle(Widget, can_focus=True):
    """A small checkbox."""

    DEFAULT_CSS = """
    Toggle { width: auto; height: 1; padding: 0 1; color: $foreground 50%; }
    Toggle.-on { color: $foreground; }
    Toggle:focus { background: $accent 30%; }
    """
    ALLOW_SELECT = False
    FOCUS_ON_CLICK = False  # The highlight would look like part of the state
    BINDINGS = [Binding("space,enter", "toggle", "Toggle")]

    value = reactive(False)

    class Changed(Message):
        def __init__(self, toggle: "Toggle") -> None:
            super().__init__()
            self.toggle = toggle

        @property
        def control(self) -> "Toggle":
            return self.toggle

    def __init__(self, label: str, value: bool, **kwargs) -> None:
        super().__init__(**kwargs)
        self._label = label
        self.set_reactive(Toggle.value, value)
        self.set_class(value, "-on")

    def render(self) -> str:
        return f"{'●' if self.value else '○'} {self._label or ('On' if self.value else 'Off')}"

    def watch_value(self, value: bool) -> None:
        self.set_class(value, "-on")

    def action_toggle(self) -> None:
        self.value = not self.value
        self.post_message(self.Changed(self))

    def on_click(self) -> None:
        self.action_toggle()


class SearchInput(TextInput):
    BINDINGS = [
        Binding("enter", "submit", "Search"),
        Binding("ctrl+p", "app.settings", "Settings"),
        Binding("f1", "app.help", "Keys"),
        Binding("ctrl+c", "app.exit", "Quit"),  # Here for the footer; the app handles it first
    ]

    def __init__(self, value: str, **kwargs) -> None:
        super().__init__(value, select_on_focus=False, **kwargs)


class SearchBar(Horizontal):
    DEFAULT_CSS = """
    SearchBar { height: 3; }
    SearchBar Label { color: $foreground 50%; padding: 1 1; }
    SearchBar Label.optional { padding: 1 1 1 0; }
    /* The borders are half a row tall, so the inputs look two rows tall, with the text in the middle */
    SearchBar Input, SearchBar Input.-invalid {
        width: 1fr; height: 3; padding: 0 1; background: $surface; background-tint: transparent;
        border: none; border-top: inner $surface; border-bottom: inner $surface;
    }
    SearchBar Input:focus, SearchBar Input.-invalid:focus {
        background: $panel; background-tint: transparent; border: none; border-top: inner $panel; border-bottom: inner $panel;
    }
    SearchBar #min-size { width: 11; }
    SearchBar #min-size.-invalid { color: $error; }
    SearchBar Toggle { margin: 1 0 1 1; }
    """
    BINDINGS = [Binding("down", "leave", show=False)]

    class Submitted(Message):
        pass

    class MinDimensionsChanged(Message):
        def __init__(self, min_dimensions: MinDimensions) -> None:
            super().__init__()
            self.min_dimensions = min_dimensions

    class Left(Message):
        """The user moved down."""

    def __init__(self, artist: str, album: str, min_dimensions: MinDimensions, front_only: bool, **kwargs) -> None:
        super().__init__(**kwargs)
        self._initial = artist, album, str(min_dimensions)
        self._front_only = Toggle("Front only", front_only, id="front-only")

    def compose(self) -> ComposeResult:
        # Not created earlier, as inputs with text need a running app
        artist, album, min_size = self._initial
        self._artist = SearchInput(artist, id="artist")
        self._album = SearchInput(album, id="album")
        self._min_size = SearchInput(min_size, id="min-size", placeholder="any")
        yield Label("Artist")
        yield self._artist
        yield Label("Album")
        yield self._album
        yield Label("Min")
        yield Label("size", classes="optional")
        yield self._min_size
        yield self._front_only

    @property
    def artist(self) -> str:
        return self._artist.value.strip()

    @property
    def album(self) -> str:
        return self._album.value.strip()

    @property
    def front_only(self) -> bool:
        return self._front_only.value

    def focus_album(self) -> None:
        self._album.focus()
        self._album.action_select_all()

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        if event.input is self._min_size:
            parsed = parse_min_dimensions(event.value)
            self._min_size.set_class(parsed is None, "-invalid")
            if parsed is not None:
                self.post_message(self.MinDimensionsChanged(parsed))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if event.input is self._min_size:
            self.post_message(self.Left())  # It already filters while typing
        elif event.input is self._artist and not self.album:
            self._album.focus()
        else:
            self.post_message(self.Submitted())

    def action_leave(self) -> None:
        self.post_message(self.Left())


@dataclass
class _Drag:
    """A source being moved with the mouse. Everything is as it was when the button was pressed."""
    source: str
    x: int
    services: ServicesConfig
    chips: List[Tuple[int, str]]
    has_moved: bool = False

    def order_at(self, x: int) -> ServicesConfig:
        """The source goes past another one once its edge has reached the middle of that one."""
        index = [name for name, _ in self.services].index(self.source)
        start = self.chips[index][0] + x - self.x
        end = start + len(self.chips[index][1])
        middles = [chip_start + len(chip) / 2 for chip_start, chip in self.chips]
        target = index + sum(end > middle for middle in middles[index + 1:]) - sum(start < middle for middle in middles[:index])
        services = list(self.services)
        services.insert(target, services.pop(index))
        return services


class SourceBar(Widget, can_focus=True):
    """Turns sources on and off and changes their order. 

    With the mouse, a click does the former. The latter is done by dragging, once `is_arranging` has been set.
    """

    DEFAULT_CSS = """
    SourceBar { height: 1; width: 1fr; }
    """
    ALLOW_SELECT = False
    FOCUS_ON_CLICK = False  # The highlight would look like part of the state
    BINDINGS = [
        Binding("left,h", "move(-1)", show=False),
        Binding("right,l", "move(1)", show=False),
        Binding("space,enter", "toggle", "On/off"),
        Binding("shift+left,H", "reorder(-1)", "Move left"),
        Binding("shift+right,L", "reorder(1)", "Move right"),
        Binding("up,k", "leave(-1)", show=False),
        Binding("down,j", "leave(1)", show=False),
    ]

    class Changed(Message):
        def __init__(self, services: ServicesConfig) -> None:
            super().__init__()
            self.services = services

    class Left(Message):
        def __init__(self, direction: int) -> None:
            super().__init__()
            self.direction = direction

    cursor = reactive(0)
    is_arranging = reactive(False)

    def __init__(self, services: ServicesConfig, **kwargs) -> None:
        super().__init__(**kwargs)
        self._services = list(services)
        self._drag: Optional[_Drag] = None  # While the mouse button is held

    def _chips(self) -> List[Tuple[int, str]]:
        """Start column and text of each source, leaving out what's scrolled off to the left."""
        is_tight = sum(len(name) + 4 for name, _ in self._services) > self.size.width
        chips, start = [], 0
        for n, (name, enabled) in enumerate(self._services):
            symbol = HANDLE if self.is_arranging else "●" if enabled else "○"
            chip = f" {symbol} {name}" + " " * (not is_tight)
            chips.append((start, chip))
            start += len(chip)
        last_start, last_chip = chips[self.cursor if self.has_focus else 0]
        offset = max(0, last_start + len(last_chip) - self.size.width)
        return [(start - offset, chip) for start, chip in chips]

    def render(self) -> Content:
        parts = []
        for n, ((start, chip), (name, enabled)) in enumerate(zip(self._chips(), self._services)):
            if start < 0:
                continue
            style = "$foreground" if enabled else "$foreground 45%"
            if name == self._drag.source if self._drag and self._drag.has_moved else self.has_focus and n == self.cursor:
                style += " on $accent 30%"
            if start + len(chip) > self.size.width:
                parts.append(Content.styled("…"[:max(0, self.size.width - start)], "$foreground 45%"))
                break
            parts.append(Content.styled(chip, style))
        return Content.assemble(*parts)

    def _change(self, services: ServicesConfig) -> None:
        self._services = services
        self.refresh()
        self.post_message(self.Changed(list(services)))

    def toggle(self, index: int) -> None:
        if index < len(self._services):
            self._change([(name, enabled != (n == index)) for n, (name, enabled) in enumerate(self._services)])

    def _source_at(self, x: int) -> Optional[str]:
        return next((name for (start, chip), (name, _) in zip(self._chips(), self._services) if 0 <= start <= x < start + len(chip)), None)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 1 and (source := self._source_at(event.x)):
            self._drag = _Drag(source, event.x, self._services, self._chips())
            self.capture_mouse()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._drag and self.is_arranging and (services := self._drag.order_at(event.x)) != self._services:
            self._services = services
            self._drag.has_moved = True
            self.refresh()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        drag, self._drag = self._drag, None
        self.release_mouse()
        if not drag:
            return
        self.refresh()
        if self._services != drag.services:
            self._change(self._services)
        elif not self.is_arranging and event.y == 0 and self._source_at(event.x) == drag.source:
            self.toggle([name for name, _ in self._services].index(drag.source))

    def action_move(self, delta: int) -> None:
        self.cursor = max(0, min(self.cursor + delta, len(self._services) - 1))

    def action_toggle(self) -> None:
        self.toggle(self.cursor)

    def action_reorder(self, delta: int) -> None:
        target = self.cursor + delta
        if 0 <= target < len(self._services):
            services = list(self._services)
            services.insert(target, services.pop(self.cursor))
            self.cursor = target
            self._change(services)

    def action_leave(self, direction: int) -> None:
        self.post_message(self.Left(direction))


class ArrangeButton(Static):
    """Makes the sources draggable."""

    DEFAULT_CSS = """
    ArrangeButton { width: auto; height: 1; padding: 0 1; color: $foreground 50%; text-wrap: nowrap; }
    ArrangeButton:hover { color: $foreground; }
    ArrangeButton.-active { color: $accent; }
    """
    ALLOW_SELECT = False

    def __init__(self, bar: SourceBar) -> None:
        super().__init__("⇄ Reorder")
        self._bar = bar

    def on_mount(self) -> None:
        self.watch(self._bar, "is_arranging", self._update, init=False)

    def _update(self, is_arranging: bool) -> None:
        self.set_class(is_arranging, "-active")
        self.update("✓ Done" if is_arranging else "⇄ Reorder")

    def on_click(self) -> None:
        self._bar.is_arranging = not self._bar.is_arranging


class SidePanel(Vertical):
    """A closer look at the selected cover, and the existing one to compare it with."""

    DEFAULT_CSS = """
    SidePanel { padding: 0 1; }
    SidePanel > Art { width: 100%; }
    SidePanel > #selected-text { width: 100%; height: 6; margin-top: 1; }
    SidePanel > #current { dock: bottom; height: 5; padding: 0 1; }
    SidePanel > #current.-empty { display: none; }
    SidePanel > #current > Horizontal { height: 5; }
    SidePanel > #current Static { width: 1fr; height: 100%; padding-left: 2; content-align: left middle; }
    """

    class Clicked(Message):
        pass

    class FullImageLoaded(Message):
        def __init__(self, image: ServiceImage) -> None:
            super().__init__()
            self.image = image

    def __init__(self, loader: ImageLoader, current_art: Optional[pathlib.Path], **kwargs) -> None:
        super().__init__(**kwargs)
        self._art = Art(loader, on_shown=self._on_shown, id="selected")
        self._text = Static(id="selected-text")
        self._loader = loader
        self._current_art = current_art
        self._image: Optional[ServiceImage] = None
        self._target = ""
        self._full_image_timer = None

    def compose(self) -> ComposeResult:
        yield self._art
        yield self._text
        current = self._load_current_art() if self._current_art else None
        with Vertical(id="current", classes="" if current else "-empty"):
            if current:
                with Horizontal():
                    yield Art(self._loader, id="current-art")
                    yield Static(current)

    def _load_current_art(self) -> Optional[str]:
        try:
            data = self._current_art.read_bytes()
            with Image.open(self._current_art) as image:
                width, height = image.size
        except (OSError, ValueError):
            return None
        self._loader.add_to_cache(str(self._current_art), data)
        return f"[$foreground 50%]Current cover[/]\n{width} × {height}"

    def on_mount(self) -> None:
        self._art.visible = False
        if arts := self.query("#current-art"):
            arts.first(Art).show(str(self._current_art))

    def on_resize(self) -> None:
        cell = terminal.cell_size()
        text_rows, current_rows = 7, 6 if self.query("#current-art") else 0
        rows = round((self.size.width) * cell.width / cell.height)
        self._art.styles.height = max(3, min(rows, self.size.height - text_rows - current_rows))
        if current_rows:
            self.query_one("#current-art").styles.width = round(5 * cell.height / cell.width)
        self._update_text()

    def show(self, image: Optional[ServiceImage], target: str) -> None:
        """`target` is where the image would be saved."""
        self._target = target
        is_new = image is not self._image
        self._image = image
        self._update_text()
        if not is_new:
            return
        self._art.visible = image is not None
        if self._full_image_timer:
            self._full_image_timer.stop()
            self._full_image_timer = None
        if image:
            thumbnail, full = image.potential.thumbnail_url, image.potential.full_image_url
            self._art.show(*dict.fromkeys((thumbnail, full) if self._loader.cached(full) else (thumbnail,)))
            self._full_image_timer = self.set_timer(FULL_IMAGE_DELAY_S, lambda: self._art.show(*dict.fromkeys((thumbnail, full))))
        else:
            self._art.show()

    def _on_shown(self, url: str) -> None:
        if self._image and url == self._image.potential.full_image_url:
            self._update_text()  # The file size is known now
            self.post_message(self.FullImageLoaded(self._image))

    def _update_text(self) -> None:
        if not (image := self._image):
            self._text.update("", layout=False)
            return
        candidate = image.potential.source_candidate
        details = [*filter(None, [text.dimensions(image)]), text.file_format(image)]
        if data := self._loader.cached(image.potential.full_image_url):
            details.append(f"{len(data) / 1_000_000:.1f} MB" if len(data) >= 1_000_000 else f"{len(data) // 1000} kB")
        source = " · ".join(filter(None, (candidate.source_service, text.image_type(image))))
        width = max(10, self._text.size.width)
        target = text.shorten_start(self._target, width - 2)
        # No markup, as titles can contain anything
        self._text.update(Content.assemble(
            (text.shorten_end(candidate.album_name or "Unknown album", 2 * width - 8), "bold"), "\n",  # At most 2 lines
            (text.shorten_end(candidate.artist_name or "Unknown artist", width), "$foreground 70%"), "\n",
            (source, "$foreground 50%"), "\n",
            " · ".join(details), "\n",
            (f"→ {target}", "$foreground 50%"),
        ), layout=False)

    def on_click(self, event: events.Click) -> None:
        if self._image and event.widget is not None and self._art in event.widget.ancestors_with_self:
            self.post_message(self.Clicked())
