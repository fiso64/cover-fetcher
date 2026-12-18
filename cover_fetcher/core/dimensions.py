# core/dimensions.py
"""The minimum-dimensions filter: parsing user input and matching images against it."""
import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from cover_fetcher.services.models import ImageResult


class Match(Enum):
    OK = "ok"
    PENDING = "pending"    # dimensions not known (yet)
    TOO_SMALL = "too_small"


@dataclass(frozen=True)
class MinDimensions:
    width: Optional[int] = None
    height: Optional[int] = None

    @property
    def is_active(self) -> bool:
        return self.width is not None or self.height is not None

    def match(self, resolved: Optional[ImageResult]) -> Match:
        if not self.is_active:
            return Match.OK
        if resolved is None or not resolved.full_width or not resolved.full_height \
                or resolved.full_width < 0 or resolved.full_height < 0:
            return Match.PENDING
        fits = (self.width is None or resolved.full_width >= self.width) and \
               (self.height is None or resolved.full_height >= self.height)
        return Match.OK if fits else Match.TOO_SMALL

    def __str__(self) -> str:
        """The text form that `parse_min_dimensions` accepts."""
        width = str(self.width) if self.width is not None else ""
        return f"{width}x{self.height}" if self.height is not None else width

    @classmethod
    def from_config(cls, width: Optional[int], height: Optional[int]) -> "MinDimensions":
        """Build from config/CLI values, where None, 0 and negatives mean 'no limit'."""
        return cls(int(width) if width and width > 0 else None, int(height) if height and height > 0 else None)


def parse_min_dimensions(text: str) -> Optional[MinDimensions]:
    """Parse '600', '600x500' or 'x500'. Empty means no filter. Returns None if invalid."""
    text = text.strip().lower()
    if not text:
        return MinDimensions()
    match = re.fullmatch(r"(\d+)(?:x(\d+))?|x(\d+)", text)
    if not match:
        return None
    width, height, height_only = (int(g) if g else None for g in match.groups())
    result = MinDimensions(width, height if height is not None else height_only)
    return None if 0 in (result.width, result.height) else result
