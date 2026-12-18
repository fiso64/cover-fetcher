"""Wording shared by the widgets."""
import pathlib
import re

from cover_fetcher.core.service_state import Phase, ServiceImage, ServiceState
from cover_fetcher.core.saving import image_extension

_ERROR_PREFIX = re.compile(r"^(Error[^:]*: )+")


def dimensions(image: ServiceImage) -> str:
    """Empty if they aren't known (yet)."""
    resolved = image.resolved
    if resolved and resolved.full_width and resolved.full_height:
        return f"{resolved.full_width} × {resolved.full_height}"
    return ""


def image_type(image: ServiceImage) -> str:
    """Empty for an ordinary front cover."""
    return "" if image.potential.is_front else image.potential.original_type or "Other"


def file_format(image: ServiceImage) -> str:
    return {"jpg": "JPEG"}.get(extension := image_extension(image.potential.full_image_url).lower(), extension.upper())


def status(state: ServiceState, was_searched: bool) -> str:
    """What to say next to the name of a source."""
    if state.is_error:
        return _ERROR_PREFIX.sub("", state.message)
    visible, pending, too_small = state.counts
    parts = []
    if visible:
        parts.append(f"{visible} cover{'s' * (visible != 1)}")
    if too_small:
        parts.append(f"{too_small} too small")
    if state.is_busy:
        if state.phase is Phase.SEARCHING:
            parts.append("searching…")
        elif pending:
            parts.append(f"checking {pending} size{'s' * (pending != 1)}…")
        else:
            parts.append("loading…")
    elif pending:
        parts.append(f"{pending} of unknown size")
    elif state.phase is Phase.ENDED and not state.images:
        parts.append({"Album not found.": "album not found", "No images found.": "no covers"}
                     .get(state.message, state.message.rstrip(".").lower()))
    elif not state.images:
        parts.append("no covers" if was_searched else "not searched yet, press r")
    return ", ".join(parts)


def short_path(path: pathlib.Path) -> str:
    try:
        return f"~/{path.relative_to(pathlib.Path.home())}"
    except ValueError:
        return str(path)


def shorten_start(text: str, width: int) -> str:
    """The end of a path says more than its start."""
    return text if len(text) <= width else "…" + text[-(width - 1):] if width > 1 else ""


def shorten_end(text: str, width: int) -> str:
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"
