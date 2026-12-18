import pathlib

import pytest

from cover_fetcher.core import saving
from cover_fetcher.services.models import AlbumCandidate, PotentialImage


def image(url="http://x/a.png", artist="Ar  tist", album='Al/bum: "X"', **kwargs):
    return PotentialImage(identifier=url, thumbnail_url=url, full_image_url=url,
                          source_candidate=AlbumCandidate("id", album, artist, "svc"), **kwargs)


@pytest.mark.parametrize("template, expected", [
    ("{type}", "Back.png"),
    ("{artist} - {album}, {type}", "Ar tist - Al bum X , Back.png"),
    ("", "Cover.png"),
    ("...", "Cover.png"),
    ("../../etc/passwd", "etc passwd.png"),
    ("  spaced  ", "spaced.png"),
])
def test_template(template, expected):
    assert saving.build_filename(image(original_type="Back", is_front=False), template) == expected


def test_front_is_always_called_cover():
    assert saving.build_filename(image(original_type="Front", is_front=True), "{type}") == "Cover.png"


def test_missing_metadata():
    assert saving.build_filename(image(artist=None, album=None, is_front=False), "{artist} - {album}") == "Cover.png"


@pytest.mark.parametrize("url, ext", [
    ("http://x/a.jpeg", "jpeg"), ("http://x/a.jpg?w=1", "jpg"), ("http://x/noext", "jpg"), ("http://x/a.toolong", "jpg"),
])
def test_extension(url, ext):
    assert saving.image_extension(url) == ext


def test_output_dir_expands_home():
    assert saving.output_dir({"default_output_dir": "~/art"}) == pathlib.Path.home() / "art"
