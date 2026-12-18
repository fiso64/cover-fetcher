import pytest

from cover_fetcher.tui.navigation import Position, step, vertical

COUNTS = [4, 0, 1, 5]  # With 3 columns: rows of 3+1, 1 and 3+2


@pytest.mark.parametrize("start, delta, expected", [
    ((0, 0), 1, (0, 1)), ((0, 3), 1, (2, 0)), ((3, 0), -1, (2, 0)), ((0, 0), -1, (0, 0)), ((3, 4), 1, (3, 4)), ((0, 0), 99, (3, 4)),
])
def test_step(start, delta, expected):
    assert step(COUNTS, Position(*start), delta) == expected


@pytest.mark.parametrize("start, direction, column, expected", [
    ((0, 0), 1, 0, (0, 3)), ((0, 2), 1, 2, (0, 3)), ((0, 3), 1, 2, (2, 0)), ((2, 0), 1, 2, (3, 2)), ((3, 1), 1, 1, (3, 4)),
    ((3, 4), 1, 1, None), ((3, 4), -1, 1, (3, 1)), ((3, 2), -1, 2, (2, 0)), ((2, 0), -1, 2, (0, 3)), ((0, 1), -1, 1, None),
])
def test_vertical(start, direction, column, expected):
    assert vertical(COUNTS, 3, Position(*start), direction, column) == expected
