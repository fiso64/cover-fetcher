"""Starts the app in the terminal or in a window.

Worker processes import this as well, so it must not do or load anything by itself.
"""
import importlib.util
import os
import sys

INSTALL_GUI = 'uv tool install --force "cover-fetcher[gui] @ git+https://github.com/fiso64/cover-fetcher"'


def _wants_gui(arguments: list) -> bool:
    choices = [argument for argument in arguments if argument in ("--gui", "--tui")]
    if choices:
        return choices[-1] == "--gui"

    from cover_fetcher.utils.config import USER_CONFIG
    if USER_CONFIG.get("gui_by_default", False):
        return True
    has_terminal = all(stream and stream.isatty() for stream in (sys.stdin, sys.stdout))
    is_asking_for_help = "-h" in arguments or "--help" in arguments
    # Started by a file manager, for example
    return not has_terminal and not is_asking_for_help and importlib.util.find_spec("PySide6") is not None


def _exit_with_error(message: str) -> None:
    if sys.platform == "win32" and sys.stderr is None:  # cover-fetcher-gui.exe has no console
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "Cover Fetcher", 0x10)
        sys.exit(1)
    sys.exit(message)


def _run_gui() -> None:
    try:
        from cover_fetcher.ui.app import run
    except ImportError as e:
        if (e.name or "").split(".")[0] not in ("PySide6", "shiboken6"):
            raise
        _exit_with_error(f"The window needs Qt, which is not installed. To install it:\n  {INSTALL_GUI}\n"
                         "Or in a clone of the repository:\n  pip install -e \".[gui]\"\n"
                         "To use the terminal instead, add --tui.")
    run()


def _run_tui() -> None:
    from cover_fetcher.cli import process_cli_arguments
    from cover_fetcher.utils.config import DEFAULT_CONFIG, USER_CONFIG
    config, _, initial_search, _, _ = process_cli_arguments(USER_CONFIG, DEFAULT_CONFIG, is_console_mode=True)
    # Over SSH, the terminal's support for all colors often goes unnoticed. Images depend on it.
    os.environ.setdefault("TEXTUAL_COLOR_SYSTEM", "truecolor")
    from cover_fetcher.tui.app import run
    sys.exit(run(config, initial_search))


def main() -> None:
    from cover_fetcher.utils.helpers import setup_logging
    setup_logging(to_console=False)  # Until it's clear that log lines won't garble the terminal interface
    if _wants_gui(sys.argv[1:]):
        setup_logging()
        _run_gui()
    else:
        _run_tui()


def main_gui() -> None:
    sys.argv.insert(1, "--gui")
    main()
