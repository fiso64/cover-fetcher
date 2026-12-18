import subprocess
from types import SimpleNamespace

import pytest

from cover_fetcher.tui import terminal
from cover_fetcher.tui.terminal import Graphics


@pytest.mark.parametrize("sixel, tgp, tmux_features, expected", [
    (True, True, None, Graphics.SIXEL),  # Konsole: its Kitty support lacks placeholders
    (False, True, None, Graphics.KITTY),
    (False, False, None, Graphics.BLOCKS),
    (True, True, "256,RGB,title", Graphics.KITTY),  # tmux claims sixel, but the terminal around it lacks it
    (True, False, "256,RGB,title", Graphics.BLOCKS),
    (True, True, "256,RGB,sixel,title\n", Graphics.SIXEL),
])
def test_detect_graphics(monkeypatch, sixel, tgp, tmux_features, expected):
    monkeypatch.delenv("COVER_FETCHER_GRAPHICS", raising=False)
    monkeypatch.delenv("TMUX", raising=False)
    if tmux_features is not None:
        monkeypatch.setenv("TMUX", "x")
        monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=tmux_features))
    monkeypatch.setattr(terminal, "_outer_terminal_has_kitty_graphics", lambda: tgp)
    monkeypatch.setattr(terminal._terminal, "probe_terminal", lambda: terminal._terminal.TerminalCapabilities((10, 20), sixel, tgp))
    assert terminal.detect_graphics() is expected


def test_graphics_can_be_forced(monkeypatch):
    monkeypatch.setenv("COVER_FETCHER_GRAPHICS", "Blocks")
    assert terminal.detect_graphics() is Graphics.BLOCKS
