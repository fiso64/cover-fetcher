# core/saving.py
"""Where and under what name an image gets saved. UI-independent."""
import pathlib
import re
from typing import Any, Mapping, Union

from cover_fetcher.services.models import ImageResult, PotentialImage
from cover_fetcher.utils.config import DEFAULT_CONFIG

AnyImage = Union[PotentialImage, ImageResult]

FALLBACK_BASENAME = "Cover"
_ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1F]')


def image_extension(url: str) -> str:
    """Extension (without the dot) to save the image at `url` with; 'jpg' if the URL has no usable one."""
    ext = pathlib.Path(url).suffix.split('?')[0]
    if not 2 <= len(ext) <= 5:
        return "jpg"
    return ext.strip('.')


def build_filename(image: AnyImage, template: str) -> str:
    """Expand {artist}, {album} and {type} in `template` into a safe filename with extension."""
    candidate = image.source_candidate
    image_type = "Cover" if image.is_front else image.original_type or "Cover"
    name = template.strip()
    name = name.replace("{artist}", candidate.artist_name or "")
    name = name.replace("{album}", candidate.album_name or "")
    name = name.replace("{type}", image_type)

    name = _ILLEGAL_FILENAME_CHARS.sub(' ', name).strip("-_. ")
    name = re.sub(r'\s+', ' ', name)
    return f"{name or FALLBACK_BASENAME}.{image_extension(image.full_image_url)}"


def filename_for(image: AnyImage, config: Mapping[str, Any]) -> str:
    return build_filename(image, config.get("default_filename", DEFAULT_CONFIG["default_filename"]))


def save_image(path: pathlib.Path, data: bytes) -> None:
    """Write the file, creating its directory if needed. Raises OSError."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def output_dir(config: Mapping[str, Any]) -> pathlib.Path:
    """The configured save directory, with ~ expanded. Not created."""
    return pathlib.Path(config.get("default_output_dir", str(pathlib.Path.home() / "Downloads"))).expanduser()
