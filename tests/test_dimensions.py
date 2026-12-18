import pytest

from cover_fetcher.core.dimensions import Match, MinDimensions, parse_min_dimensions
from cover_fetcher.services.models import AlbumCandidate, ImageResult


def result(w, h):
    return ImageResult(thumbnail_url="", full_image_url="", source_candidate=AlbumCandidate("id"),
                       source_potential_image_identifier="x", full_width=w, full_height=h)


@pytest.mark.parametrize("text, expected", [
    ("", (None, None)), ("600", (600, None)), (" 600X500 ", (600, 500)), ("x500", (None, 500)),
])
def test_parse_valid(text, expected):
    parsed = parse_min_dimensions(text)
    assert (parsed.width, parsed.height) == expected
    assert parse_min_dimensions(str(parsed)) == parsed


@pytest.mark.parametrize("text", ["0", "600x", "600x0", "x0", "0x600", "abc", "-5", "6 00"])
def test_parse_invalid(text):
    assert parse_min_dimensions(text) is None


def test_from_config_ignores_non_positive():
    assert MinDimensions.from_config(0, -1) == MinDimensions()
    assert MinDimensions.from_config(None, 9) == MinDimensions(None, 9)


@pytest.mark.parametrize("dims, resolved, expected", [
    (MinDimensions(), None, Match.OK),
    (MinDimensions(10), None, Match.PENDING),
    (MinDimensions(10), result(0, 0), Match.PENDING),
    (MinDimensions(10), result(10, 1), Match.OK),
    (MinDimensions(10, 10), result(10, 9), Match.TOO_SMALL),
    (MinDimensions(None, 10), result(1, 10), Match.OK),
])
def test_match(dims, resolved, expected):
    assert dims.match(resolved) is expected
