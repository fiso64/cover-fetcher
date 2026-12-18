"""Text inputs with the usual keys for moving and deleting by words."""
import sys

from textual import events
from textual._ansi_sequences import ANSI_SEQUENCES_KEYS
from textual.binding import Binding
from textual.geometry import Region
from textual.keys import Keys
from textual.widgets import Input


class TextInput(Input):
    BINDINGS = [
        Binding("alt+left,alt+b", "cursor_left_word", show=False),
        Binding("alt+right,alt+f", "cursor_right_word", show=False),
        Binding("alt+shift+left", "cursor_left_word(True)", show=False),
        Binding("alt+shift+right", "cursor_right_word(True)", show=False),
        Binding("ctrl+backspace,alt+backspace", "delete_left_word", show=False),  # Textual deletes to the right
        Binding("ctrl+delete,alt+delete,alt+d", "delete_right_word", show=False),
    ]

    def _show_cursor(self) -> None:
        if self.has_focus:
            self.scroll_to_region(Region(self._cursor_offset, 0, 1, 1), force=True, animate=False)

    def on_focus(self) -> None:
        # Not right away, as a click still has to be matched with the text as it was
        self.call_after_refresh(self._show_cursor)

    def on_resize(self, event: events.Resize) -> None:
        self.call_after_refresh(self._show_cursor)

    def on_blur(self) -> None:
        self.scroll_to(0, animate=False, force=True)  # The start says more


def fix_ctrl_backspace() -> None:
    """Terminals (and tmux) without the Kitty keyboard protocol send a character for it that Textual takes for Backspace."""
    if _backspace_sends_delete():
        ANSI_SEQUENCES_KEYS["\x08"] = (Keys.ControlW,)


def _backspace_sends_delete() -> bool:
    if sys.platform == "win32":
        return False
    import termios
    try:
        return termios.tcgetattr(sys.__stdin__.fileno())[6][termios.VERASE] == b"\x7f"
    except (termios.error, AttributeError, OSError, ValueError):
        return False
