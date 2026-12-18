import sys

import pytest

from cover_fetcher import main
from cover_fetcher.utils import config


@pytest.mark.parametrize("arguments, gui_by_default, has_terminal, has_qt, expected", [
    ([], False, True, True, False),
    ([], True, True, True, True),
    (["--gui"], False, True, True, True),
    (["--tui"], True, True, True, False),
    (["--gui", "--tui"], False, True, True, False),
    ([], False, False, True, True),  # Started without a terminal
    ([], False, False, False, False),
    (["--help"], False, False, True, False),  # cover-fetcher --help | less
])
def test_which_interface(monkeypatch, arguments, gui_by_default, has_terminal, has_qt, expected):
    class Stream:
        def isatty(self):
            return has_terminal

    with monkeypatch.context() as patch:
        patch.setitem(config.USER_CONFIG, "gui_by_default", gui_by_default)
        patch.setattr(sys, "stdin", Stream())
        patch.setattr(sys, "stdout", Stream())
        patch.setattr(main.importlib.util, "find_spec", lambda name: object() if has_qt else None)
        result = main._wants_gui(arguments)
    assert result is expected


def test_windows_app_always_opens_a_window(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert main._wants_gui(["--tui"])
