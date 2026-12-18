"""The scrolling view of all covers, grouped by source."""
import time
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Tuple, Union

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Vertical, VerticalScroll
from textual.content import Content
from textual.geometry import Region
from textual.message import Message
from textual.widgets import Static

from cover_fetcher.core.dimensions import Match
from cover_fetcher.core.image_loader import ImageLoader
from cover_fetcher.core.service_state import ServiceImage, ServiceState
from cover_fetcher.tui import navigation, terminal, text
from cover_fetcher.tui.images import Art
from cover_fetcher.tui.navigation import Position

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SPINNER_INTERVAL_S = 0.1
OPEN_DELAY_S = 0.3  # A click on the selected cover opens it, unless it turns out to be a double click, which saves
FRAME = 2  # Cells that the frame around a cover takes up in either direction
CAPTION = 1
MIN_COVER_ROWS = 4


class Tile(Vertical):
    """A cover in the grid."""

    DEFAULT_CSS = """
    Tile { border: round $background; }
    Tile:hover { border: round $foreground 25%; }
    Tile.-selected { border: round $foreground 45%; }
    Tile Art { height: 1fr; }
    Tile .caption { height: 1; width: 100%; text-align: center; color: $foreground 55%; }
    Tile.-selected .caption { color: $foreground; }
    """
    ALLOW_SELECT = False

    class Clicked(Message):
        def __init__(self, tile: "AnyTile", count: int) -> None:
            super().__init__()
            self.tile, self.count = tile, count

    def __init__(self, image: ServiceImage, loader: ImageLoader) -> None:
        super().__init__()
        self.image = image
        self._loader = loader
        self._caption = ""

    def compose(self) -> ComposeResult:
        yield Art(self._loader)
        caption = Static(classes="caption", markup=False)
        caption.ALLOW_SELECT = False  # A double click saves the cover
        yield caption

    def on_mount(self) -> None:
        self.query_one(Art).show(self.image.potential.thumbnail_url)
        self.update_caption()

    def update_caption(self) -> None:
        if not self.children:  # Too early. `is_mounted` would still be false in `on_mount`.
            return
        image_type = text.image_type(self.image)
        size = text.dimensions(self.image).replace(" ", "") if image_type else text.dimensions(self.image)
        caption = f"{size} {image_type}".strip() or "…"
        if caption != self._caption:
            self._caption = caption
            self.query_one(".caption", Static).update(caption, layout=False)

    def on_click(self, event: events.Click) -> None:
        self.post_message(self.Clicked(self, event.chain))


class MoreTile(Static):
    """Loads more covers from a source."""

    DEFAULT_CSS = """
    MoreTile { height: 100%; border: round $background; content-align: center middle; text-align: center; color: $foreground 55%; }
    MoreTile:hover { border: round $foreground 25%; color: $foreground; }
    MoreTile.-selected { border: round $foreground 45%; color: $foreground; }
    """
    ALLOW_SELECT = False

    def __init__(self) -> None:
        super().__init__("+\nLoad more")

    def on_click(self, event: events.Click) -> None:
        self.post_message(Tile.Clicked(self, event.chain))


AnyTile = Union[Tile, MoreTile]


class Section(Vertical):
    """The covers of one source below a line with its name and status."""

    DEFAULT_CSS = """
    Section { height: auto; }
    Section > .header { height: 1; width: 100%; padding: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    Section > .covers { layout: grid; }
    """

    def __init__(self, state: ServiceState, loader: ImageLoader) -> None:
        super().__init__()
        self.state = state
        self.was_searched = False
        self._loader = loader
        self._tiles: Dict[Any, Tile] = {}
        self._more = MoreTile()
        self._header = Static(classes="header")
        self._covers = Container(self._more, classes="covers")
        self._columns, self._tile_height = 1, 1

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._covers

    @property
    def items(self) -> List[AnyTile]:
        """What can be selected, in order."""
        items: List[AnyTile] = [tile for tile in self._tiles.values() if tile.display]
        return items + [self._more] if self._more.display else items

    def clear(self) -> None:
        for tile in self._tiles.values():
            tile.remove()
        self._tiles.clear()

    def sync(self) -> List[Tile]:
        """Show the current state. Returns the tiles that are new."""
        new = []
        for key, image in self.state.images.items():
            if key not in self._tiles:
                new.append(tile := Tile(image, self._loader))
                self._tiles[key] = tile
            self._tiles[key].display = self.state.match(image) is Match.OK
            self._tiles[key].update_caption()
        if new:
            self._covers.mount(*new, before=self._more)
        self._more.display = self.state.can_load_more or (self.state.is_loading_more and bool(self._tiles))
        self._more.update("Loading…" if self.state.is_loading_more else "+\nLoad more")
        self._update_height()
        self.update_header()
        return new

    def update_header(self) -> None:
        status_style = "$error" if self.state.is_error else "$foreground 50%"
        spinner = f"{SPINNER[int(time.monotonic() / SPINNER_INTERVAL_S) % len(SPINNER)]} " if self.state.is_busy else ""
        self._header.update(Content.assemble(
            (self.state.name, "bold"), "  ", (spinner, "$accent"), (text.status(self.state, self.was_searched), status_style)), layout=False)

    def lay_out(self, columns: int, tile_width: int, tile_height: int) -> None:
        self._columns, self._tile_height = columns, tile_height
        self._update_height()
        styles = self._covers.styles
        styles.grid_size_columns = columns
        styles.grid_columns = str(tile_width)
        styles.grid_rows = str(tile_height)

    @property
    def full_height(self) -> int:
        return 1 + -(-len(self.items) // self._columns) * self._tile_height

    def _update_height(self) -> None:
        self._covers.display = self.full_height > 1
        self._covers.styles.height = self.full_height - 1


class Selection(NamedTuple):
    section: Section
    tile: AnyTile

    @property
    def image(self) -> Optional[ServiceImage]:
        return self.tile.image if isinstance(self.tile, Tile) else None


class Results(VerticalScroll, can_focus=True):
    DEFAULT_CSS = """
    Results { scrollbar-size-vertical: 1; scrollbar-gutter: stable; overflow-x: hidden;
              scrollbar-color: $panel; scrollbar-color-hover: $foreground 40%; scrollbar-color-active: $accent;
              scrollbar-background: $background; scrollbar-background-hover: $background; scrollbar-background-active: $background; }
    Results:focus .-selected { border: round $accent; }
    """

    BINDINGS = [
        Binding("enter", "open", "View"),
        Binding("space", "open", show=False),
        Binding("s", "save", "Save"),
        Binding("S", "save_as", show=False),
        Binding("o", "browser", show=False),
        Binding("y", "copy_url", show=False),
        Binding("m", "load_more", "More"),
        Binding("left,h", "step(-1)", show=False),
        Binding("right,l", "step(1)", show=False),
        Binding("up,k", "vertical(-1)", show=False),
        Binding("down,j", "vertical(1)", show=False),
        Binding("pageup", "page(-1)", show=False),
        Binding("pagedown", "page(1)", show=False),
        Binding("home,g", "edge(-1)", show=False),
        Binding("end,G", "edge(1)", show=False),
        Binding("plus,equals_sign", "resize_covers(1)", show=False),
        Binding("minus", "resize_covers(-1)", show=False),
    ]

    class Selected(Message):
        """Another cover, or none, is selected."""

    class OpenRequested(Message):
        pass

    class SaveRequested(Message):
        def __init__(self, ask: bool = False) -> None:
            super().__init__()
            self.ask = ask

    class BrowserRequested(Message):
        pass

    class CopyRequested(Message):
        pass

    class MoreRequested(Message):
        def __init__(self, service_name: str) -> None:
            super().__init__()
            self.service_name = service_name

    class LeftAtTop(Message):
        """The user moved up from the first row."""

    class CoversResized(Message):
        def __init__(self, rows: int) -> None:
            super().__init__()
            self.rows = rows

    def __init__(self, loader: ImageLoader, cover_rows: int, **kwargs) -> None:
        super().__init__(**kwargs)
        self._loader = loader
        self._cover_rows = max(MIN_COVER_ROWS, cover_rows)  # As desired. The actual number is adjusted to fill the width.
        self._sections: Dict[str, Section] = {}
        self._columns = 1
        self._tile_height = 1
        self._selected: Optional[AnyTile] = None
        self._selected_by_user = False
        self._column = 0  # Kept while moving up and down, even through shorter rows
        self._open_timer = None
        self._held: Optional[Tuple[AnyTile, float]] = None  # Keep this tile at this distance from the top

    def on_mount(self) -> None:
        self.set_interval(SPINNER_INTERVAL_S, self._spin)

    def _spin(self) -> None:
        for section in self._sections.values():
            if section.state.is_busy:
                section.update_header()

    # --- Content ---

    def set_states(self, states: Mapping[str, ServiceState]) -> None:
        """Show these sources, in this order."""
        for name in [name for name, section in self._sections.items() if states.get(name) is not section.state]:
            self._sections.pop(name).remove()
        for name, state in states.items():
            if name not in self._sections:
                self._sections[name] = Section(state, self._loader)
                self.mount(self._sections[name])
        ordered = {name: self._sections[name] for name in states}
        if list(ordered) != list(self._sections):
            self._sections = ordered
            self.sort_children(key=lambda section: list(ordered.values()).index(section))
        self._lay_out()
        for name in states:
            self.sync(name)

    def clear(self) -> None:
        """Forget everything for a new search."""
        for section in self._sections.values():
            section.clear()
            section.was_searched = True
            section.sync()
        self._selected_by_user = False
        self.scroll_home(animate=False)
        self._select(None)

    def sync(self, name: str) -> None:
        """Show the current state of a source."""
        section = self._sections.get(name)
        if not section:
            return
        self._hold_selected_in_place()
        index = section.items.index(self._selected) if self._selected in section.items else None
        new = section.sync()
        if new and self._selected is section._more:
            self._select(new[0], by_user=True)
        if not self._selected_by_user:
            self._select(self._first_cover())
        elif not self._position(self._selected):  # It has been hidden
            neighbors = section.items[:(index or 0) + 1]
            self._select(neighbors[-1] if neighbors else self._first_cover(), by_user=True)

    def _first_cover(self) -> Optional[Tile]:
        items = [item for section in self._sections.values() for item in section.items]
        return next((item for item in items if isinstance(item, Tile)), None)

    def _hold_selected_in_place(self) -> None:
        """Covers arriving further up must not push away what the user is looking at. Call before they are added."""
        if self._held or not self._selected_by_user or not self._position(self._selected):
            return
        distance = self._region_of(self._selected).y - self.scroll_y
        if 0 <= distance < self.size.height:
            self._held = self._selected, distance
            self.set_timer(0.3, self._release)

    def _release(self) -> None:
        self._held = None

    def watch_virtual_size(self) -> None:
        """The layout has changed, but nothing has been drawn yet."""
        if self._held and self._held[0] is self._selected and self._position(self._selected):
            tile, distance = self._held
            self.scroll_to(y=self._region_of(tile).y - distance, animate=False, immediate=True)

    def _region_of(self, tile: AnyTile) -> Region:
        """Where the tile belongs in the scrolled content. Unlike its `region`, also right before the layout has caught up."""
        section_number, index = self._position(tile)
        sections = list(self._sections.values())
        y = sum(section.full_height for section in sections[:section_number]) + 1 + index // self._columns * self._tile_height
        return Region(0, y, 1, self._tile_height)

    # --- Selection ---

    @property
    def selection(self) -> Optional[Selection]:
        for section in self._sections.values():
            if self._selected in section.items:
                return Selection(section, self._selected)
        return None

    @property
    def _counts(self) -> List[int]:
        return [len(section.items) for section in self._sections.values()]

    def _position(self, tile: Optional[AnyTile]) -> Optional[Position]:
        for n, section in enumerate(self._sections.values()):
            if tile in (items := section.items):
                return Position(n, items.index(tile))
        return None

    def _select(self, tile: Optional[AnyTile], by_user: bool = False) -> None:
        self._selected_by_user = by_user
        if tile is self._selected:
            return
        if self._selected:
            self._selected.remove_class("-selected")
        self._selected = tile
        if tile:
            tile.add_class("-selected")
            if by_user:
                self._reveal(tile)
        self.post_message(self.Selected())

    def _select_at(self, position: Position) -> None:
        self._select(list(self._sections.values())[position.section].items[position.index], by_user=True)

    def _reveal(self, tile: AnyTile) -> None:
        region = self._region_of(tile)
        if self._position(tile).index < self._columns:  # First row: include the header
            region = Region(region.x, region.y - 1, region.width, region.height + 1)
        self._held = None
        self.scroll_to_region(region, animate=False)

    def step(self, delta: int) -> bool:
        """Select the next or previous item. Returns whether there was one."""
        position = self._position(self._selected)
        if not position:
            return False
        new = navigation.step(self._counts, position, delta)
        self._select_at(new)
        self._column = new.index % self._columns
        return new != position

    def step_cover(self, delta: int) -> bool:
        """Like `step`, but skips over 'Load more'."""
        before = self._selected
        while self.step(delta):
            if isinstance(self._selected, Tile):
                return True
        if before:
            self._select(before, by_user=True)
        return False

    def step_source(self, direction: int) -> bool:
        """Select the first cover of the next or previous source that has any. Returns whether there was one."""
        position = self._position(self._selected)
        if not position:
            return False
        sections = list(self._sections.values())
        for section in sections[position.section + 1:] if direction > 0 else reversed(sections[:position.section]):
            if section.items and isinstance(section.items[0], Tile):
                self._select(section.items[0], by_user=True)
                self._column = 0
                return True
        return False

    def _vertical(self, direction: int) -> bool:
        position = self._position(self._selected)
        new = position and navigation.vertical(self._counts, self._columns, position, direction, self._column)
        if new:
            self._select_at(new)
        return bool(new)

    # --- Actions ---

    def action_step(self, delta: int) -> None:
        self.step(delta)

    def action_vertical(self, direction: int) -> None:
        if not self._vertical(direction):
            if direction < 0:
                self.scroll_home(animate=False)
                self.post_message(self.LeftAtTop())
            else:
                self.scroll_end(animate=False)  # There may be sources without covers below

    def action_page(self, direction: int) -> None:
        for _ in range(max(1, self.size.height // self._tile_height)):
            if not self._vertical(direction):
                break

    def action_edge(self, direction: int) -> None:
        self.step(direction * sum(self._counts))

    def action_open(self) -> None:
        if not (selection := self.selection):
            return
        if selection.image:
            self.post_message(self.OpenRequested())
        else:
            self.post_message(self.MoreRequested(selection.section.state.name))

    def action_save(self) -> None:
        self.post_message(self.SaveRequested())

    def action_save_as(self) -> None:
        self.post_message(self.SaveRequested(ask=True))

    def action_browser(self) -> None:
        self.post_message(self.BrowserRequested())

    def action_copy_url(self) -> None:
        self.post_message(self.CopyRequested())

    def action_load_more(self) -> None:
        if selection := self.selection:
            self.post_message(self.MoreRequested(selection.section.state.name))

    def check_action(self, action: str, parameters: tuple) -> Optional[bool]:
        if not self.screen.is_active:
            return False  # A dialog is open and has its own keys. This keeps ours out of the footer.
        selection = self.selection
        if action in ("open", "save"):
            return bool(selection)
        if action == "load_more":
            return bool(selection and selection.section.state.can_load_more)
        return True

    def action_resize_covers(self, delta: int) -> None:
        """Fit one cover less or more into a row."""
        columns = self._columns - delta
        tile_width, cover_rows = self._tile_for(columns) if columns else (0, 0)
        if MIN_COVER_ROWS <= cover_rows <= self._max_cover_rows:
            self._cover_rows = cover_rows
            self._lay_out()
            self.call_after_refresh(self._reveal_selected)
            self.post_message(self.CoversResized(cover_rows))

    def on_tile_clicked(self, event: Tile.Clicked) -> None:
        event.stop()
        was_selected = event.tile is self._selected
        self._select(event.tile, by_user=True)
        if position := self._position(event.tile):
            self._column = position.index % self._columns
        if self._open_timer:
            self._open_timer.stop()
            self._open_timer = None
        if isinstance(event.tile, MoreTile):
            if event.count == 1:
                self.action_open()
        elif event.count == 2:
            self.action_save()
        elif event.count == 1 and was_selected:
            self._open_timer = self.set_timer(OPEN_DELAY_S, self.action_open)

    # --- Layout ---

    @property
    def _available_width(self) -> int:
        return self.scrollable_content_region.width

    @property
    def _max_cover_rows(self) -> int:
        """Below its header, a whole cover should fit on the screen."""
        return max(MIN_COVER_ROWS, self.size.height - 1 - CAPTION - FRAME)

    def _tile_for(self, columns: int) -> Tuple[int, int]:
        """Width of a tile and height of the (square) cover in it, so that `columns` tiles fill the width."""
        cell = terminal.cell_size()
        tile_width = self._available_width // columns
        return tile_width, round((tile_width - FRAME) * cell.width / cell.height)

    def _lay_out(self) -> None:
        if self._available_width <= FRAME:
            return
        cell = terminal.cell_size()
        wanted_rows = min(self._cover_rows, self._max_cover_rows)
        wanted_width = wanted_rows * cell.height / cell.width + FRAME
        self._columns = max(1, round(self._available_width / wanted_width))
        tile_width, cover_rows = self._tile_for(self._columns)
        if cover_rows > self._max_cover_rows:
            self._columns += 1
            tile_width, cover_rows = self._tile_for(self._columns)
        self._tile_height = max(1, cover_rows) + CAPTION + FRAME
        for section in self._sections.values():
            section.lay_out(self._columns, tile_width, self._tile_height)
        if position := self._position(self._selected):
            self._column = position.index % self._columns

    def on_resize(self) -> None:
        self._lay_out()
        self.call_after_refresh(self._reveal_selected)

    def _reveal_selected(self) -> None:
        if self._selected and self._selected_by_user:
            self._reveal(self._selected)
