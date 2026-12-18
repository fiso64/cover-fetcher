"""Cursor movement through covers that are laid out as sections of rows. Independent of any widget."""
from typing import NamedTuple, Optional, Sequence


class Position(NamedTuple):
    section: int
    index: int


def step(counts: Sequence[int], position: Position, delta: int) -> Position:
    """Move by `delta` covers in reading order, across sections, stopping at the ends."""
    flat = sum(counts[:position.section]) + position.index + delta
    flat = max(0, min(flat, sum(counts) - 1))
    for section, count in enumerate(counts):
        if flat < count:
            return Position(section, flat)
        flat -= count
    return position


def vertical(counts: Sequence[int], columns: int, position: Position, direction: int, column: int) -> Optional[Position]:
    """Move one row down (1) or up (-1), as close to `column` as the row allows. None if there is no such row.

    `counts` are the numbers of covers per section, `columns` how many fit in a row. Sections start on a new row.
    """
    section, index = position
    row_start = (index // columns + direction) * columns
    if not 0 <= row_start < counts[section]:
        section += direction
        while 0 <= section < len(counts) and not counts[section]:
            section += direction
        if not 0 <= section < len(counts):
            return None
        row_start = 0 if direction > 0 else (counts[section] - 1) // columns * columns
    return Position(section, min(row_start + column, counts[section] - 1))
