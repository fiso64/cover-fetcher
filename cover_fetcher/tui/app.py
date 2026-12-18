"""The terminal interface: puts the widgets together and connects them to the search session."""
import logging
import pathlib
import sys
import webbrowser
from typing import Any, Dict, List, Optional

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Footer, Input, Static

from cover_fetcher.core import saving
from cover_fetcher.core.dimensions import MinDimensions
from cover_fetcher.core.image_loader import ImageLoader
from cover_fetcher.core.service_state import ServiceImage
from cover_fetcher.core.session import SearchSession, SessionError, complete_services_config
from cover_fetcher.services.models import ImageResult
from cover_fetcher.services.worker import CMD_Search
from cover_fetcher.tui import images, terminal, text
from cover_fetcher.tui.images import Art
from cover_fetcher.tui.inputs import fix_ctrl_backspace
from cover_fetcher.tui.results import Results
from cover_fetcher.tui.screens import Help, SavePrompt, Settings, Viewer
from cover_fetcher.tui.widgets import ArrangeButton, SearchBar, SidePanel, SourceBar, Toggle
from cover_fetcher.utils.config import DEFAULT_CONFIG, USER_CONFIG, USER_CONFIG_FILE, get_initial_config_loading_errors, save_user_config

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 0.05
SIDE_PANEL_MIN_WIDTH = 90


class CoverFetcherApp(App):
    ENABLE_COMMAND_PALETTE = False
    AUTO_FOCUS = None

    CSS = """
    #top { margin: 0 1 0 0; }
    #sources { height: 1; margin: 0 1 1 0; }
    #main { height: 1fr; }
    Results { width: 1fr; }
    SidePanel { width: 40%; max-width: 70; }
    #info { width: 100%; height: 1; padding: 0 1; color: $foreground 70%; display: none; }
    .-narrow SidePanel { display: none; }
    .-narrow SearchBar #min-size { width: 7; }
    .-narrow SearchBar Label.optional { display: none; }
    .-narrow #info { display: block; }
    .-narrow ArrangeButton { width: 3; }  /* Only the icon */
    #welcome { width: 1fr; height: 1fr; content-align: center middle; text-align: center; color: $foreground 50%; }
    Footer { background: $background; color: $foreground 60%; padding: 0 1; }
    Footer FooterKey { background: $background; margin: 0 2 0 0; }
    FooterKey .footer-key--key { color: $accent; background: $background; }
    FooterKey .footer-key--description { color: $foreground 60%; background: $background; }
    Toast { background: $surface; max-width: 60; }
    """

    BINDINGS = [
        Binding("slash", "focus_search", "Search"),
        Binding("r", "search", show=False),
        Binding("f", "toggle_front_only", show=False),
        Binding("comma", "letter('settings')", "Settings"),
        Binding("question_mark", "letter('help')", "Keys"),
        Binding("q", "quit", "Quit"),
        Binding("escape", "escape", show=False),
        Binding("ctrl+c", "exit", show=False, priority=True),
        Binding("ctrl+p", "settings", show=False),
        Binding("f1", "help", show=False),
        *(Binding(str(n), f"toggle_source({n - 1})", show=False) for n in range(1, 10)),
    ]

    def __init__(self, config: Dict[str, Any], session: SearchSession, initial_search: Optional[CMD_Search] = None) -> None:
        super().__init__()
        self.title = "Cover Fetcher"
        self.saved_paths: List[pathlib.Path] = []
        self._config = config
        self._session = session
        self._loader = ImageLoader()
        self._initial_search = initial_search
        self._has_searched = initial_search is not None
        self._possible_actions = (False, False)

        current_art = config.get("current_album_art_path")
        self.search_bar = SearchBar(initial_search.artist if initial_search else "", initial_search.album if initial_search else "",
                                    session.min_dimensions, bool(config.get("front_only", True)), id="top")
        self.source_bar = SourceBar(session.services)
        self.results = Results(self._loader, int(config.get("tui_cover_rows", DEFAULT_CONFIG["tui_cover_rows"])))
        self.side_panel = SidePanel(self._loader, pathlib.Path(current_art) if current_art else None)
        self._info = Static(id="info", markup=False)
        self._welcome = Static("Type an artist and an album, then press Enter.", id="welcome")

    def compose(self) -> ComposeResult:
        yield self.search_bar
        with Horizontal(id="sources"):
            yield self.source_bar
            yield ArrangeButton(self.source_bar)
        yield self._welcome
        with Horizontal(id="main"):
            yield self.results
            yield self.side_panel
        yield self._info
        yield Footer(compact=True, show_command_palette=False)

    def on_mount(self) -> None:
        theme = self._theme_to_use
        self.register_theme(theme)
        self.theme = theme.name
        self._show_results(self._has_searched)
        self.results.set_states(self._session.states)
        if self._has_searched:
            self.results.clear()
            self.results.focus()
        else:
            self.search_bar.query_one("#artist").focus()
        self.set_interval(POLL_INTERVAL_S, self._poll)
        for error in get_initial_config_loading_errors():
            self.notify(error, title="Configuration", severity="warning", timeout=10, markup=False)

    _theme_to_use = terminal.DARK

    def on_resize(self, event) -> None:
        terminal.refresh_cell_size()
        self.screen_stack[0].set_class(event.size.width < SIDE_PANEL_MIN_WIDTH, "-narrow")

    def on_unmount(self) -> None:
        self._loader.close()

    def _show_results(self, show: bool) -> None:
        self._welcome.display = not show
        self.query_one("#main").display = show

    # --- Keys ---

    def get_key_display(self, binding: Binding) -> str:
        return {"enter": "Enter", "escape": "Esc", "space": "Space", "ctrl+c": "Ctrl+C", "ctrl+p": "Ctrl+P", "f1": "F1",
                "shift+left": "Shift+←", "shift+right": "Shift+→"}.get(binding.key) or super().get_key_display(binding)

    def check_action(self, action: str, parameters: tuple) -> Optional[bool]:
        is_main_screen = len(self.screen_stack) == 1
        if action in ("letter", "focus_search", "quit", "search", "toggle_front_only", "toggle_source"):
            # While typing, these are just letters
            return is_main_screen and not isinstance(self.focused, Input)
        if action in ("settings", "help", "escape"):
            return is_main_screen
        return True

    async def action_letter(self, action: str) -> None:
        """For keys that type a letter in an input, but have a counterpart that works everywhere."""
        await self.run_action(action)

    def action_exit(self) -> None:
        """Ctrl+C: copies if there's something to copy."""
        selected = self.screen.get_selected_text() or (self.focused.selected_text if isinstance(self.focused, Input) else "")
        if selected:
            self.copy_to_clipboard(selected)
            self.screen.clear_selection()
            self.notify("Copied.", timeout=1.5)
        else:
            self.exit()

    # --- Searching ---

    def action_search(self) -> None:
        if not self.search_bar.album:
            self.notify("Enter an album to search for.", severity="warning")
            self.search_bar.focus_album()
            return
        try:
            self._session.search(self.search_bar.artist, self.search_bar.album, self.search_bar.front_only, self._batch_size)
        except SessionError as e:
            self._show_error(str(e))
            return
        self._loader.clear_cache()
        self._show_results(True)
        self.results.clear()
        self.results.focus()

    @property
    def _batch_size(self) -> int:
        return int(self._config.get("batch_size") or DEFAULT_CONFIG["batch_size"])

    def _poll(self) -> None:
        changed = set()
        for event in self._session.poll():
            name = getattr(event, "service_name", None)
            changed.update([name] if name else self._session.states)
        for name in changed:
            self.results.sync(name)
        if changed:
            self._update_selected()

    def on_search_bar_submitted(self) -> None:
        self.action_search()

    def on_search_bar_min_dimensions_changed(self, event: SearchBar.MinDimensionsChanged) -> None:
        if event.min_dimensions != self._session.min_dimensions:
            self._session.set_min_dimensions(event.min_dimensions)
            for name in self._session.states:
                self.results.sync(name)

    def on_toggle_changed(self, event: Toggle.Changed) -> None:
        if event.toggle.id == "front-only":
            self._save_setting("front_only", event.toggle.value)
            if self._has_searched_now:
                self.notify("Press r to search again.", timeout=3)

    @property
    def _has_searched_now(self) -> bool:
        return not self._welcome.display

    def on_source_bar_changed(self, event: SourceBar.Changed) -> None:
        self._session.set_services(event.services)
        self._save_setting("services", [list(service) for service in event.services])
        self.results.set_states(self._session.states)

    def on_results_more_requested(self, event: Results.MoreRequested) -> None:
        try:
            self._session.load_more(event.service_name, self._batch_size)
        except SessionError as e:
            self._show_error(str(e))
        self.results.sync(event.service_name)

    # --- The selected cover ---

    @property
    def _selected_image(self) -> Optional[ServiceImage]:
        selection = self.results.selection
        return selection.image if selection else None

    def _target_path(self, image: ServiceImage) -> pathlib.Path:
        return saving.output_dir(self._config) / saving.filename_for(image.best, self._config)

    def _update_selected(self) -> None:
        selection = self.results.selection
        possible_actions = bool(selection), bool(selection and selection.section.state.can_load_more)
        if possible_actions != self._possible_actions:
            self._possible_actions = possible_actions
            self.refresh_bindings()  # Rebuilds the footer, which is slow
        image = self._selected_image
        self.side_panel.show(image, text.short_path(self._target_path(image)) if image else "")
        if image:
            candidate = image.potential.source_candidate
            self._info.update(" · ".join(filter(None, (text.dimensions(image), candidate.album_name, candidate.artist_name))), layout=False)
        else:
            self._info.update("", layout=False)

    def on_results_selected(self) -> None:
        self._update_selected()

    def on_results_open_requested(self) -> None:
        self._open_viewer()

    def on_side_panel_clicked(self) -> None:
        self._open_viewer()

    def on_side_panel_full_image_loaded(self, event: SidePanel.FullImageLoaded) -> None:
        """Fill in the dimensions if the source could not find them out."""
        potential = event.image.potential
        state = self._session.states.get(potential.source_candidate.source_service)
        if state and not event.image.resolved and (size := images.size_of(self._loader.cached(potential.full_image_url))):
            state.resolve_image(ImageResult.from_potential_image(potential, *size))
            self.results.sync(state.name)
            self._update_selected()

    def _open_viewer(self) -> None:
        if self._selected_image:
            self.push_screen(Viewer(self._loader))

    def on_results_browser_requested(self) -> None:
        self.open_in_browser()

    def on_results_copy_requested(self) -> None:
        self.copy_url()

    def open_in_browser(self) -> None:
        if image := self._selected_image:
            webbrowser.open(image.potential.full_image_url)

    def copy_url(self) -> None:
        if image := self._selected_image:
            self.copy_to_clipboard(image.potential.full_image_url)
            self.notify("Copied the link to the image.", timeout=2)

    # --- Saving ---

    def on_results_save_requested(self, event: Results.SaveRequested) -> None:
        self.save_selected(ask=event.ask)

    def save_selected(self, ask: bool = False) -> None:
        if not (image := self._selected_image):
            return
        path = self._target_path(image)
        if self._config.get("no_save_prompt", False) and not ask:
            self._save(image, path)
        else:
            self.push_screen(SavePrompt(path), lambda chosen: chosen and self._save(image, chosen))

    def _save(self, image: ServiceImage, path: pathlib.Path) -> None:
        url = image.potential.full_image_url
        if not self._loader.cached(url):
            self.notify(text.short_path(path), title="Downloading…", timeout=3, markup=False)
        self._loader.load(url, lambda data: self.call_from_thread(self._write, path, data),
                          lambda error: self.call_from_thread(self._save_failed, path, "Could not download", error))

    def _save_failed(self, path: pathlib.Path, title: str, reason: str) -> None:
        self.clear_notifications()
        self._show_error(f"{text.short_path(path)}\n{reason}", title)

    def _write(self, path: pathlib.Path, data: bytes) -> None:
        replaces = path.exists()
        try:
            saving.save_image(path, data)
        except OSError as e:
            self._save_failed(path, "Could not save", e.strerror or str(e))
            return
        self.saved_paths.append(path)
        self.clear_notifications()
        self.notify(text.short_path(path), title="Saved, replacing the old file" if replaces else "Saved", markup=False)
        if self._config.get("exit_on_download", False):
            self.exit()

    # --- Moving between the parts of the screen ---

    def action_focus_search(self) -> None:
        self.search_bar.focus_album()

    def on_search_bar_left(self) -> None:
        self.source_bar.focus()

    def on_source_bar_left(self, event: SourceBar.Left) -> None:
        if event.direction < 0:
            self.search_bar.query_one("#album").focus()
        elif self._has_searched_now:
            self.results.focus()

    def on_results_left_at_top(self) -> None:
        self.source_bar.focus()

    def action_escape(self) -> None:
        if self.source_bar.is_arranging:
            self.source_bar.is_arranging = False
        elif not self.results.has_focus and self._has_searched_now:
            self.results.focus()
        elif self._session.is_searching:
            try:
                self._session.cancel()
            except SessionError as e:
                self._show_error(str(e))
            for name in self._session.states:
                self.results.sync(name)

    # --- Settings ---

    def action_toggle_source(self, index: int) -> None:
        self.source_bar.toggle(index)

    def action_toggle_front_only(self) -> None:
        self.search_bar.query_one("#front-only", Toggle).action_toggle()

    def on_results_covers_resized(self, event: Results.CoversResized) -> None:
        self._save_setting("tui_cover_rows", event.rows)

    def action_settings(self) -> None:
        self.push_screen(Settings(self._config), self._apply_settings)

    def _apply_settings(self, changes: Optional[Dict[str, Any]]) -> None:
        for key, value in (changes or {}).items():
            self._save_setting(key, value)
        self._update_selected()

    def _save_setting(self, key: str, value: Any) -> None:
        self._config[key] = USER_CONFIG[key] = value
        if not save_user_config():
            self._show_error(f"Could not write {USER_CONFIG_FILE}", "Settings not saved")

    def action_help(self) -> None:
        self.push_screen(Help())

    def _show_error(self, message: str, title: str = "Error") -> None:
        logger.error(f"{title}: {message}")
        self.notify(message, title=title, severity="error", timeout=8, markup=False)


def run(config: Dict[str, Any], initial_search: Optional[CMD_Search]) -> int:
    """Returns the exit code."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("The terminal interface needs a terminal.", file=sys.stderr)
        return 1
    fix_ctrl_backspace()
    Art.graphics = terminal.detect_graphics()
    CoverFetcherApp._theme_to_use = terminal.theme_for(config.get("theme", "auto"))
    logger.info(f"Graphics: {Art.graphics}, cell size: {terminal.cell_size()}")

    services = complete_services_config(config.get("services", DEFAULT_CONFIG["services"]))
    session = SearchSession(services, MinDimensions.from_config(config.get("min_width"), config.get("min_height")))
    app = None
    try:
        session.start(initial_search)  # Before the app, as processes can't be started properly while Textual owns the output
        app = CoverFetcherApp(config, session, initial_search)
        app.run()
    except SessionError as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        session.close()
    for path in app.saved_paths:
        print(path)
    return app.return_code or 0
