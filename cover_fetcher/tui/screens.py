"""Everything that opens on top of the main screen."""
import pathlib
import time
from typing import Any, Dict, Optional

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Footer, Input, Label, Static

from cover_fetcher.core.image_loader import ImageLoader
from cover_fetcher.core.service_state import ServiceImage
from cover_fetcher.tui import text
from cover_fetcher.tui.images import Art
from cover_fetcher.tui.widgets import Toggle
from cover_fetcher.utils.config import CONFIG_ITEM_DEFINITIONS, ConfigCategory, ConfigItem, ConfigUIType

WHEEL_PAUSE_S = 0.12  # Terminals send several events per notch, but the viewer moves by one cover per notch


class Viewer(Screen):
    """One cover, as large as possible."""

    DEFAULT_CSS = """
    Viewer Art { height: 1fr; background: $background; }
    Viewer #caption { height: 1; text-align: center; }
    """
    BINDINGS = [
        Binding("escape,enter,space,q", "close", "Back"),
        Binding("s", "save", "Save"),
        Binding("S", "save_as", show=False),
        Binding("left,h", "step(-1)", show=False),
        Binding("right,l", "step(1)", "Cover", key_display="← →"),
        Binding("up,k,pageup", "step_source(-1)", show=False),
        Binding("down,j,pagedown", "step_source(1)", "Source", key_display="↑ ↓"),
        Binding("o", "browser", "Browser"),
        Binding("y", "copy_url", "Copy link"),
    ]

    def __init__(self, loader: ImageLoader) -> None:
        super().__init__()
        self._loader = loader
        self._art = Art(loader, on_shown=self._update_caption)
        self._caption = Static(id="caption", markup=False)
        self._image: Optional[ServiceImage] = None
        self._last_wheel = 0.0

    def compose(self) -> ComposeResult:
        yield self._art
        yield self._caption
        yield Footer(compact=True, show_command_palette=False)

    def on_mount(self) -> None:
        self._show()

    def _show(self) -> None:
        selection = self.app.results.selection
        if not selection or not selection.image:
            return
        self._image = selection.image
        potential = self._image.potential
        self._art.show(*dict.fromkeys((potential.thumbnail_url, potential.full_image_url)))
        self._update_caption()

    def _update_caption(self, shown_url: str = "") -> None:
        candidate = self._image.potential.source_candidate
        loading = "" if self._loader.cached(self._image.potential.full_image_url) else "loading full size…"
        self._caption.update(" · ".join(filter(None, (
            text.dimensions(self._image), candidate.album_name, candidate.artist_name, candidate.source_service,
            text.image_type(self._image), loading))))

    def action_step(self, delta: int) -> None:
        if self.app.results.step_cover(delta):
            self._show()

    def action_step_source(self, direction: int) -> None:
        if self.app.results.step_source(direction):
            self._show()

    def _wheel(self, event: events.MouseEvent, delta: int) -> None:
        event.stop()
        now = time.monotonic()
        is_new_notch, self._last_wheel = now - self._last_wheel > WHEEL_PAUSE_S, now
        if is_new_notch:
            self.action_step(delta)

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self._wheel(event, 1)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self._wheel(event, -1)

    def on_click(self, event: events.Click) -> None:
        if event.widget is not None and self._art in event.widget.ancestors_with_self:
            self.action_close()

    def action_close(self) -> None:
        self.dismiss()

    def action_save(self) -> None:
        self.app.save_selected()

    def action_save_as(self) -> None:
        self.app.save_selected(ask=True)

    def action_browser(self) -> None:
        self.app.open_in_browser()

    def action_copy_url(self) -> None:
        self.app.copy_url()


class SavePrompt(ModalScreen[Optional[pathlib.Path]]):
    """Asks for the path at the bottom of the screen, leaving the covers visible."""

    DEFAULT_CSS = """
    SavePrompt { align: left bottom; background: transparent; }
    SavePrompt > Vertical { height: auto; background: $surface; border-top: tall $accent; padding: 0 1; }
    SavePrompt Horizontal { height: 1; }
    SavePrompt Label { padding-right: 1; }
    SavePrompt Input { width: 1fr; border: none; height: 1; padding: 0; background: $surface; }
    SavePrompt Input:focus { border: none; }
    SavePrompt #hint { color: $foreground 50%; height: 1; }
    SavePrompt #hint.-warning { color: $warning; }
    """
    BINDINGS = [Binding("escape", "cancel")]

    def __init__(self, path: pathlib.Path) -> None:
        super().__init__()
        self._input = Input(text.short_path(path), compact=True, select_on_focus=False)
        self._hint = Static(id="hint")

    def compose(self) -> ComposeResult:
        with Vertical():
            with Horizontal():
                yield Label("Save as")
                yield self._input
            yield self._hint

    def on_mount(self) -> None:
        self._input.focus()
        self._input.cursor_position = len(self._input.value)

    @property
    def _path(self) -> pathlib.Path:
        return pathlib.Path(self._input.value.strip()).expanduser().absolute()

    def _problem(self) -> str:
        if not self._input.value.strip() or self._path.is_dir():
            return "Needs a file name"
        return ""

    def on_input_changed(self) -> None:
        exists = not self._problem() and self._path.exists()
        self._hint.set_class(exists, "-warning")
        self._hint.update(("This file exists and will be replaced.  " if exists else "") + "[b]Enter[/b] Save  [b]Esc[/b] Cancel")

    def on_input_submitted(self) -> None:
        if problem := self._problem():
            self._hint.add_class("-warning")
            self._hint.update(problem)
        else:
            self.dismiss(self._path)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss(None)


class _Dialog(ModalScreen):
    """A box in the middle of the screen."""

    DEFAULT_CSS = """
    _Dialog { align: center middle; background: transparent; }
    _Dialog > VerticalScroll { width: 76; max-width: 95%; height: auto; max-height: 100%; padding: 1 2;
                               background: $background; border: round $foreground 40%; border-title-color: $foreground; }
    _Dialog .hint { color: $foreground 50%; margin-top: 1; }
    """

    def on_click(self, event: events.Click) -> None:
        if event.widget is self:
            self.dismiss()


class Help(_Dialog):
    DEFAULT_CSS = """
    Help Static { width: auto; }
    """
    BINDINGS = [Binding("escape,q,question_mark,enter,space", "dismiss", show=False)]

    TEXT = """\
[b]Covers[/b]
  [$accent]Arrows[/]         Move                  [$accent]/[/]      Search
  [$accent]Enter[/]          View large            [$accent]r[/]      Search again
  [$accent]s[/]  [$accent]S[/]           Save, save as…        [$accent]Esc[/]    Stop searching
  [$accent]m[/]              Load more             [$accent]+[/] [$accent]-[/]    Cover size
  [$accent]o[/]              Open in browser       [$accent]f[/]      Front covers only
  [$accent]y[/]              Copy link             [$accent],[/]      Settings

[b]Mouse[/b]
  [$accent]Click[/]          Select, then view     [$accent]Double-click[/]  Save

[b]Sources[/b]  (the line below the search)
  [$accent]1[/]-[$accent]9[/]  [$accent]Space[/]     On or off             [$accent]Shift+← →[/]     Change the order
  [$accent]Click[/]          On or off             [$accent]⇄[/], then drag  Change the order

Drag to select text, [$accent]Ctrl+C[/] copies it. Otherwise it quits, like [$accent]q[/].
Letters [$accent]hjkl[/] [$accent]g[/] [$accent]G[/] work as arrows, Home and End."""

    def compose(self) -> ComposeResult:
        with VerticalScroll() as box:
            box.border_title = "Keys"
            yield Static(self.TEXT)


class Settings(_Dialog):
    """Edits the settings that also matter without a window. Dismissed with the changed ones."""

    DEFAULT_CSS = """
    Settings Grid { grid-size: 2; grid-columns: 34 1fr; grid-rows: 1; grid-gutter: 1 2; height: auto; }
    Settings Input { border: none; height: 1; padding: 0 1; background: $surface; }
    Settings Input:focus { border: none; background: $panel; }
    Settings Input.-invalid { color: $error; }
    Settings Toggle { width: 1fr; padding: 0; }
    Settings #tooltip { height: 3; margin-top: 1; color: $foreground 50%; }
    """
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("ctrl+s", "save", show=False),
        Binding("down", "app.focus_next", show=False),
        Binding("up", "app.focus_previous", show=False),
    ]

    ITEMS = [item for item in CONFIG_ITEM_DEFINITIONS
             if item.show_in_settings_ui and item.category is ConfigCategory.BEHAVIOR]

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__()
        self._config = config
        self._tooltip = Static(id="tooltip", markup=False)

    def compose(self) -> ComposeResult:
        with VerticalScroll() as box:
            box.border_title = "Settings"
            with Grid():
                for item in self.ITEMS:
                    yield Label(item.label)
                    value = self._config.get(item.key, item.default)
                    if item.ui_type is ConfigUIType.BOOL:
                        yield Toggle("", bool(value), id=item.key)
                    else:
                        yield Input("" if value is None else str(value), id=item.key, compact=True, select_on_focus=False,
                                    placeholder=item.placeholder or str(item.default))
            yield self._tooltip
            yield Static("[b]Enter[/b] Save  [b]Esc[/b] Cancel  [b]↑ ↓[/b] Move  [b]Space[/b] Switch on or off", classes="hint")

    def on_mount(self) -> None:
        self.query_one(VerticalScroll).can_focus = False
        self.query_one(f"#{self.ITEMS[0].key}").focus()

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        tooltip = next((item.tooltip for item in self.ITEMS if item.key == event.widget.id), None)
        self._tooltip.update((tooltip or "").replace("'Save As...' dialog", "question where to save"))

    @staticmethod
    def _parse(item: ConfigItem, value: str) -> Any:
        """Raises ValueError."""
        value = value.strip()
        if not value:
            return item.default
        if item.ui_type is ConfigUIType.NUMBER:
            number = int(value)
            if not item.min_val <= number <= item.max_val:
                raise ValueError
            return number
        return value

    def on_input_changed(self, event: Input.Changed) -> None:
        item = next(item for item in self.ITEMS if item.key == event.input.id)
        try:
            self._parse(item, event.value)
        except ValueError:
            event.input.add_class("-invalid")
        else:
            event.input.remove_class("-invalid")

    def on_input_submitted(self) -> None:
        self.action_save()

    def action_save(self) -> None:
        changes = {}
        for item in self.ITEMS:
            widget = self.query_one(f"#{item.key}")
            try:
                value = widget.value if isinstance(widget, Toggle) else self._parse(item, widget.value)
            except ValueError:
                widget.focus()
                return
            if value != self._config.get(item.key, item.default):
                changes[item.key] = value
        self.dismiss(changes)

    def action_cancel(self) -> None:
        self.dismiss({})
