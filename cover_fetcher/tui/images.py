"""Showing images in the terminal."""
import asyncio
import base64
import io
import itertools
import logging
import os
from typing import Callable, List, NamedTuple, Optional, Tuple

from PIL import Image
from rich.segment import Segment
from rich.style import Style
from textual.app import ComposeResult
from textual.reactive import reactive
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Static
from textual_image.renderable.tgp import _NUMBER_TO_DIACRITIC
from textual_image.widget import HalfcellImage, SixelImage

from cover_fetcher.core.image_loader import ImageLoader
from cover_fetcher.tui import terminal
from cover_fetcher.tui.terminal import Graphics

logger = logging.getLogger(__name__)


class Picture(NamedTuple):
    """An image scaled to fill an area of terminal cells, padded where the proportions differ."""
    columns: int
    rows: int
    image: Image.Image
    png: Optional[bytes]  # only for Kitty


def size_of(data: Optional[bytes]) -> Optional[Tuple[int, int]]:
    try:
        with Image.open(io.BytesIO(data or b"")) as image:
            return image.size
    except (OSError, ValueError):
        return None


def prepare(data: bytes, columns: int, rows: int, cell: terminal.CellSize, for_kitty: bool, background: terminal.RGB) -> Picture:
    """Slow for large images; meant to run on a background thread."""
    width, height = columns * cell.width, rows * cell.height
    with Image.open(io.BytesIO(data)) as source:
        source.draft("RGB", (width, height))  # Lets JPEGs decode at a fraction of their size, if that suffices
        has_alpha = source.mode in ("RGBA", "LA", "PA") or "transparency" in source.info
        image = source.convert("RGBA" if has_alpha else "RGB")
    scale = min(width / image.width, height / image.height)
    image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS, reducing_gap=3)

    canvas = Image.new("RGBA", (width, height), (*background, 0)) if for_kitty else Image.new("RGB", (width, height), background)
    canvas.paste(image, ((width - image.width) // 2, (height - image.height) // 2), image if has_alpha else None)
    if not for_kitty:
        return Picture(columns, rows, canvas, None)
    png = io.BytesIO()
    canvas.save(png, "PNG", compress_level=1)
    return Picture(columns, rows, canvas, png.getvalue())


# --- Kitty graphics protocol ---
#
# An image is sent to the terminal once. From then on it's shown by printing placeholder characters that say which image
# and which part of it belongs in a cell. So to Textual, images are plain text: they can scroll, be covered and be cut
# off without sending them again. https://sw.kovidgoyal.net/kitty/graphics-protocol/#unicode-placeholders

_PLACEHOLDER = "\U0010eeee"
_MAX_CELLS = len(_NUMBER_TO_DIACRITIC) - 1
_CHUNK_SIZE = 4096
_image_ids = itertools.count(1)


def _new_image_id() -> int:
    """24 bits, as placeholders encode it as their text color. Differs between runs in the same terminal."""
    return (os.getpid() * 0x1003 + next(_image_ids)) % 0xFFFFFF + 1


def _graphics_command(payload: bytes = b"", **keys: object) -> str:
    chunks = [payload[i:i + _CHUNK_SIZE] for i in range(0, len(payload), _CHUNK_SIZE)] or [b""]
    commands = []
    for n, chunk in enumerate(chunks):
        if len(chunks) > 1:
            keys["m"] = int(n < len(chunks) - 1)
        control = ",".join(f"{key}={value}" for key, value in keys.items())
        commands.append(terminal._terminal.prepare_terminal_sequence(f"\x1b_G{control};{chunk.decode()}\x1b\\"))
        keys = {"q": 2}
    return "".join(commands)


class _KittyArt(Widget):
    """The image area of `Art` for terminals with the Kitty protocol."""

    def __init__(self) -> None:
        super().__init__()
        self._picture: Optional[Picture] = None
        self._image_id = 0
        self._strips: List[Strip] = []

    def display_picture(self, picture: Optional[Picture]) -> None:
        old_id, self._image_id = self._image_id, 0
        self._strips = []
        if picture and picture.rows <= _MAX_CELLS and picture.columns <= _MAX_CELLS:
            self._image_id = _new_image_id()
            self._write(_graphics_command(base64.b64encode(picture.png), a="T", U=1, f=100, t="d", i=self._image_id,
                                          c=picture.columns, r=picture.rows, q=2))
            style = Style(color=f"#{self._image_id:06x}")
            for row in range(picture.rows):
                text = "".join(f"{_PLACEHOLDER}{chr(_NUMBER_TO_DIACRITIC[row])}{chr(_NUMBER_TO_DIACRITIC[column])}"
                               for column in range(picture.columns))
                self._strips.append(Strip([Segment(text, style)], picture.columns))
        self.refresh()
        if old_id:  # Only once the new image has replaced it on screen, or there would be a gap
            self.call_after_refresh(self._delete, old_id)

    def render_line(self, y: int) -> Strip:
        background = self.rich_style
        if y >= len(self._strips):
            return Strip.blank(self.size.width, background)
        return self._strips[y].adjust_cell_length(self.size.width, background).apply_style(Style(bgcolor=background.bgcolor))

    def _delete(self, image_id: int) -> None:
        self._write(_graphics_command(a="d", d="I", i=image_id, q=2))

    def _write(self, sequence: str) -> None:
        if driver := self.app._driver:
            driver.write(sequence)

    def on_unmount(self) -> None:
        if self._image_id:
            self._delete(self._image_id)


class Art(Widget):
    """Shows an image from the web, scaled to the size of the widget."""

    DEFAULT_CSS = """
    Art { layers: image message; }
    Art.-blank { background: $surface; }
    Art.-sixel > ._image { width: 1fr; margin-right: 1; }
    Art > ._image { width: 100%; height: 100%; layer: image; }
    Art > .message { width: 100%; height: 100%; content-align: center middle; color: $foreground 50%; layer: message; visibility: hidden; }
    Art.-blank > .message { visibility: visible; }
    Art.-blank > ._image { visibility: hidden; }
    """

    graphics = Graphics.BLOCKS  # Set at startup
    message = reactive("", layout=False)

    def __init__(self, loader: ImageLoader, on_shown: Optional[Callable[[str], None]] = None, **kwargs) -> None:
        super().__init__(classes="-blank", **kwargs)
        self._loader = loader
        self._on_shown = on_shown
        self._urls: Tuple[str, ...] = ()  # of one image, from worst to best quality
        self._shown_quality = -1
        self._shown_size: Optional[Tuple[int, int]] = None
        self._generation = 0  # Tells late results of earlier requests apart

    def compose(self) -> ComposeResult:
        area = {Graphics.KITTY: _KittyArt, Graphics.SIXEL: SixelImage, Graphics.BLOCKS: HalfcellImage}[self.graphics]()
        area.add_class("_image")
        area.ALLOW_SELECT = False
        self.set_class(self.graphics is Graphics.SIXEL, "-sixel")  # Konsole erases the cell next to a sixel image
        yield area
        yield Static(classes="message")

    def watch_message(self, message: str) -> None:
        if self.is_mounted:
            self.query_one(".message", Static).update(message, layout=False)

    def show(self, *urls: str) -> None:
        """Show an image, given its URLs from worst to best quality. The best one so far is shown.

        Adding better URLs of the same image later keeps showing what's there until they have loaded.
        """
        if urls == self._urls:
            return
        is_same_image = bool(self._urls) and urls[:len(self._urls)] == self._urls
        known = len(self._urls) if is_same_image else 0
        self._urls = urls
        if not is_same_image:
            self._generation += 1
            if not (urls and any(self._loader.cached(url) for url in urls)):
                self._clear()  # Otherwise it's there in an instant, and clearing would flicker
            self._shown_quality = -1
        self._request(known)

    def _clear(self) -> None:
        self.add_class("-blank")
        self.message = ""
        self._shown_size = None
        if self.is_mounted:
            self._display(None)

    def _display(self, picture: Optional[Picture]) -> None:
        area = self.query_one("._image")
        if isinstance(area, _KittyArt):
            area.display_picture(picture)
        else:
            area.image = picture.image if picture else None

    def on_resize(self) -> None:
        if self._shown_size != self._area_size:
            self._generation += 1
            self._shown_quality, first = -1, max(0, self._shown_quality)
            self._request(first)

    @property
    def _area_size(self) -> Tuple[int, int]:
        return self.size.width - (self.graphics is Graphics.SIXEL), self.size.height

    def _request(self, first: int) -> None:
        columns, rows = self._area_size
        if not self.is_mounted or not columns or not rows:
            return
        loop = asyncio.get_running_loop()
        cell, background = terminal.cell_size(), self.parent.background_colors[1].rgb
        generation = self._generation

        def hand_over(callback, *args) -> None:
            try:
                loop.call_soon_threadsafe(callback, *args)
            except RuntimeError:  # The app has just been closed
                pass

        for quality, url in list(enumerate(self._urls))[first:]:
            def loaded(data: bytes, quality: int = quality) -> None:
                if generation != self._generation:
                    return
                try:
                    picture = prepare(data, columns, rows, cell, self.graphics is Graphics.KITTY, background)
                except Exception as e:  # Pillow raises all kinds
                    logger.warning(f"Could not decode {self._urls[quality]}: {e}")
                    hand_over(self._failed, generation, "Not an image")
                else:
                    hand_over(self._loaded, generation, quality, picture)

            self._loader.load(url, loaded, lambda error: hand_over(self._failed, generation, "Could not load"))

    def _loaded(self, generation: int, quality: int, picture: Picture) -> None:
        if generation != self._generation or quality < self._shown_quality or not self.is_mounted:
            return
        self._shown_quality = quality
        self._shown_size = (picture.columns, picture.rows)
        self._display(picture)
        self.remove_class("-blank")
        if self._on_shown:
            self._on_shown(self._urls[quality])

    def _failed(self, generation: int, message: str) -> None:
        if generation == self._generation and self._shown_quality < 0 and self.is_mounted:
            self._clear()
            self.message = message
