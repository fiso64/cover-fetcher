"""What the terminal can do and what it looks like.

It has to be asked before Textual starts, as Textual takes over the keyboard input that the answers arrive on.
"""
import enum
import logging
import os
import re
import subprocess
import sys
from typing import Dict, NamedTuple, Tuple

from textual.color import Color
from textual.theme import Theme
from textual_image import _terminal

logger = logging.getLogger(__name__)

RGB = Tuple[int, int, int]


class Graphics(enum.Enum):
    KITTY = "kitty"
    SIXEL = "sixel"
    BLOCKS = "blocks"  # two "pixels" per character; works everywhere


class CellSize(NamedTuple):
    width: int
    height: int


def detect_graphics() -> Graphics:
    if forced := os.environ.get("COVER_FETCHER_GRAPHICS"):
        return Graphics(forced.lower())
    capabilities = _terminal.probe_terminal()
    if os.environ.get("TMUX"):
        capabilities = capabilities._replace(tgp=_outer_terminal_has_kitty_graphics())
    # Konsole and WezTerm claim to support the Kitty protocol, but not the part that we need (Unicode placeholders).
    # They do support sixel, which Kitty and Ghostty don't.
    if capabilities.sixel and _outer_terminal_has_sixel():
        return Graphics.SIXEL
    return Graphics.KITTY if capabilities.tgp else Graphics.BLOCKS


def _outer_terminal_has_kitty_graphics() -> bool:
    """tmux passes this question on (if `allow-passthrough` is on), but answers the rest of the probe itself.

    So the probe ends before this answer arrives. Reading it here also keeps it from being taken for key presses.
    """
    if not (sys.__stdin__ and sys.__stdin__.isatty() and sys.__stdout__ and sys.__stdout__.isatty()):
        return False
    image_id = os.getpid()
    reply = ""
    try:
        with _terminal.capture_mode():
            sys.__stdout__.write(_terminal.prepare_terminal_sequence(f"\x1b_Gi={image_id},s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\"))
            sys.__stdout__.flush()
            while not (answer := re.search(rf"\x1b_Gi={image_id};(.*?)\x1b\\", reply)):
                reply += _terminal.read(sys.__stdin__.fileno(), 1, 0.5) or ""
        return answer.group(1) == "OK"
    except (_terminal.TerminalError, TimeoutError, OSError) as e:
        logger.info(f"No graphics through tmux. They need 'set -g allow-passthrough on' in tmux.conf. ({e!r})")
        return False


def _outer_terminal_has_sixel() -> bool:
    """tmux always claims to support sixel itself, even if the terminal that it runs in can't show it."""
    if not os.environ.get("TMUX"):
        return True
    try:
        features = subprocess.run(["tmux", "display-message", "-p", "#{client_termfeatures}"],
                                  capture_output=True, text=True, timeout=2, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(f"Could not ask tmux about the terminal: {e}")
        return False
    return "sixel" in features.strip().split(",")


def cell_size() -> CellSize:
    return CellSize(*_terminal.get_cell_size())


def refresh_cell_size() -> None:
    """Notice a changed font size. Cheap; call whenever the terminal was resized."""
    try:
        rows, columns, width, height = _terminal.get_tiocgwinsz()
    except OSError:
        return
    if rows and columns and width and height:
        size = _terminal.CellSize(width // columns, height // rows)
        _terminal.probe_terminal._result = _terminal.probe_terminal()._replace(cell_size=size)


# --- Colors ---

_COLOR_REPLY = re.compile(r"\x1b\](10|11|4;\d+);rgba?:([0-9a-f]+)/([0-9a-f]+)/([0-9a-f]+)", re.IGNORECASE)
_BLUE, _BRIGHT_BLUE = "4;4", "4;12"


def _query_colors() -> Dict[str, Color]:
    """The terminal's foreground (10), background (11) and blues (4;n), as far as it tells."""
    if not (sys.__stdin__ and sys.__stdin__.isatty() and sys.__stdout__ and sys.__stdout__.isatty()):
        return {}
    try:
        with _terminal.capture_until_primary_da(1.0) as reply:
            for what in ("10", "11", _BLUE, _BRIGHT_BLUE):
                sys.__stdout__.write(f"\x1b]{what};?\x1b\\")
            sys.__stdout__.write("\x1b[c")  # Answered by all terminals, so there's no need to wait for a timeout
            sys.__stdout__.flush()
    except (_terminal.TerminalError, TimeoutError, OSError) as e:
        logger.warning(f"Could not ask the terminal for its colors: {e}")
        return {}
    return {what: Color(*(int(part, 16) * 255 // (16 ** len(part) - 1) for part in parts))
            for what, *parts in _COLOR_REPLY.findall(reply.sequence)}


def _is_legible(color: Color, background: Color) -> bool:
    return abs(color.brightness - background.brightness) > 0.3


def _theme(name: str, foreground: Color, background: Color, accent: Color) -> Theme:
    return Theme(
        name=name, dark=background.brightness < 0.5,
        primary=accent.hex, accent=accent.hex, foreground=foreground.hex, background=background.hex,
        surface=background.blend(foreground, 0.09).hex, panel=background.blend(foreground, 0.16).hex,
        error="#e5484d", warning="#e0a82e", success="#46a758",
    )


DARK = _theme("cover-dark", Color.parse("#dcdcdc"), Color.parse("#161616"), Color.parse("#6cb6ff"))
LIGHT = _theme("cover-light", Color.parse("#1f2328"), Color.parse("#fbfbfb"), Color.parse("#0a66c2"))


def theme_for(setting: str) -> Theme:
    """`setting` is the config's 'auto', 'light' or 'dark'. 'auto' blends in with the terminal's own colors."""
    if setting in ("light", "dark"):
        return LIGHT if setting == "light" else DARK
    colors = _query_colors()
    foreground, background = colors.get("10"), colors.get("11")
    if not foreground or not background or not _is_legible(foreground, background):
        return DARK
    fallback = DARK if background.brightness < 0.5 else LIGHT
    accent = next((colors[blue] for blue in (_BLUE, _BRIGHT_BLUE)
                   if blue in colors and _is_legible(colors[blue], background)), Color.parse(fallback.primary))
    return _theme("cover-terminal", foreground, background, accent)
