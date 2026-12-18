"""Offline tests with responses in the format the services sent in December 2026."""
import io
import json

import pytest
import requests

from cover_fetcher.retrievers.bandcamp import BandcampRetriever
from cover_fetcher.retrievers.base_retriever import RetrieverAPIError, RetrieverDataError, RetrieverError
from cover_fetcher.retrievers.itunes import ITunesRetriever
from cover_fetcher.retrievers.lastfm import LastFmRetriever
from cover_fetcher.retrievers import lidarr
from cover_fetcher.retrievers.lidarr import LidarrRetriever
from cover_fetcher.retrievers.vgmdb import VGMDBRetriever


@pytest.fixture
def http(monkeypatch):
    """Answers requests from a list of (status, body, headers); records what was asked."""
    class Http:
        answers, calls = [], []

        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            status, body, headers = self.answers.pop(0)
            response = requests.Response()
            response.status_code, response.url = status, url
            response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
            response.headers.update(headers)
            response.request = requests.Request(method, url).prepare()
            return response

    fake = Http()
    fake.answers, fake.calls = [], []
    monkeypatch.setattr(requests, "request", fake.request)
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: fake.request("GET", url, **kwargs))
    return fake


def ok(body):
    return 200, body, {}


def bandcamp_item(**changes):
    return {"type": "a", "art_id": 3411624925, "name": "Geogaddi", "band_name": "Boards of Canada",
            "item_url_path": "https://boardsofcanada.bandcamp.com/album/geogaddi", **changes}


def test_bandcamp(http):
    http.answers = [ok({"auto": {"results": [bandcamp_item(), bandcamp_item(art_id=None)]}})]
    retriever = BandcampRetriever()
    [candidate] = retriever.search_album_candidates("Boards of Canada", "Geogaddi")
    method, _, kwargs = http.calls[0]
    assert method == "POST" and kwargs["json"]["search_text"] == "Geogaddi Boards of Canada"
    assert (candidate.album_name, candidate.artist_name) == ("Geogaddi", "Boards of Canada")
    [image] = retriever.list_potential_images(candidate)
    assert image.full_image_url == "https://f4.bcbits.com/img/a3411624925_0.jpg"
    assert image.is_front


def test_bandcamp_no_results_and_changed_format(http):
    http.answers = [ok({"auto": {"results": []}}), ok({"something": "else"})]
    assert BandcampRetriever().search_album_candidates("", "x") == []
    with pytest.raises(RetrieverDataError):
        BandcampRetriever().search_album_candidates("", "x")


def lastfm_album(name, artist, image="300x300/abc.png"):
    url = f"https://lastfm.freetls.fastly.net/i/u/{image}" if image else ""
    return {"name": name, "artist": artist, "url": f"https://www.last.fm/music/{artist}/{name}",
            "image": [{"#text": url, "size": "extralarge"}]}


@pytest.fixture
def lastfm():
    retriever = LastFmRetriever()
    retriever.api_key = "key"
    return retriever


def search_result(*albums):
    return ok({"results": {"albummatches": {"album": list(albums)}}})


def test_lastfm_puts_exact_album_then_right_artist_first(http, lastfm):
    http.answers = [ok({"album": lastfm_album("Hits", "Right")}),
                    search_result(lastfm_album("Hits", "Wrong"), lastfm_album("Hits", "Right"), lastfm_album("Hits 2", "right"),
                                  lastfm_album("Hits", "NoCover", None),
                                  lastfm_album("Hits", "Placeholder", "300x300/c6f59c1e5e7240a4c0d427abd71f3dbb.png"))]
    candidates = lastfm.search_album_candidates("Right", "Hits")
    assert [(c.album_name, c.artist_name) for c in candidates] == [("Hits", "Right"), ("Hits 2", "right"), ("Hits", "Wrong")]
    [image] = lastfm.list_potential_images(candidates[0])
    assert image.full_image_url == "https://lastfm.freetls.fastly.net/i/u/o/abc.png"


def test_lastfm_unknown_exact_album_still_searches(http, lastfm):
    http.answers = [(404, {"error": 6, "message": "Album not found"}, {}), search_result(lastfm_album("A", "B"))]
    assert len(lastfm.search_album_candidates("B", "A")) == 1


def test_lastfm_key_problems(http, lastfm):
    http.answers = [(403, {"error": 10, "message": "Invalid API key"}, {})]
    with pytest.raises(RetrieverError, match="rejected the API key"):
        lastfm.search_album_candidates("", "A")
    lastfm.api_key = None
    with pytest.raises(RetrieverError, match="requires an API key"):
        lastfm.search_album_candidates("", "A")


def test_itunes_asks_for_a_size_the_server_accepts():
    _, full = ITunesRetriever()._derive_image_urls("https://is1-ssl.mzstatic.com/image/thumb/a/b.jpg/100x100bb.jpg")
    assert full == "https://is1-ssl.mzstatic.com/image/thumb/a/b.jpg/10000x0w-999.jpg"


def test_cloudflare_check_is_named_in_the_error(http, monkeypatch):
    monkeypatch.setattr(VGMDBRetriever, "_try_init_scraper", lambda self: False)
    http.answers = [(403, b"Just a moment...", {"cf-mitigated": "challenge"})]
    with pytest.raises(RetrieverAPIError, match="vgmdb.net is blocking automated access"):
        VGMDBRetriever().search_album_candidates("", "Chrono Trigger")


def test_musicbrainz_gives_up_soon(monkeypatch):
    import musicbrainzngs
    from cover_fetcher.retrievers import musicbrainz
    tries = []

    class DownServer:
        def open(self, request, body=None):
            tries.append(1)
            raise musicbrainzngs.compat.HTTPError("url", 502, "Bad Gateway", {}, io.BytesIO())

    monkeypatch.setattr(musicbrainzngs.musicbrainz.time, "sleep", lambda seconds: None)
    with pytest.raises(musicbrainzngs.NetworkError):
        musicbrainzngs.musicbrainz._safe_read(DownServer(), None)
    assert len(tries) == musicbrainz.MAX_TRIES


def test_api_key_stays_out_of_the_log(monkeypatch, lastfm, caplog):
    def fail(*args, **kwargs):
        raise requests.exceptions.ConnectionError("Max retries exceeded with url: /2.0/?api_key=SECRET&format=json")
    monkeypatch.setattr(requests, "request", fail)
    lastfm.api_key = "SECRET"
    with caplog.at_level("DEBUG"), pytest.raises(RetrieverError) as error:
        lastfm.search_album_candidates("", "A")
    assert "api_key=..." in caplog.text
    assert "SECRET" not in caplog.text + str(error.value)


def lidarr_album(title, *cover_types):
    return {"id": title, "title": title, "artists": [{"artistname": "Sigur Rós"}],
            "images": [{"CoverType": t, "remoteUrl": f"https://coverartarchive.org/release/r/{n}-1200.jpg"}
                       for n, t in enumerate(cover_types)]}


def test_lidarr(http):
    http.answers = [ok([lidarr_album("Von", "Cover"), lidarr_album("No images"), lidarr_album("( )", "Cover", "Disc")])]
    retriever = LidarrRetriever()
    candidates = retriever.search_album_candidates("Sigur Rós", "()")
    assert [c.album_name for c in candidates] == ["( )", "Von"]
    front, disc = retriever.list_potential_images(candidates[0])
    assert front.full_image_url == "https://coverartarchive.org/release/r/0.jpg"
    assert front.thumbnail_url == "https://coverartarchive.org/release/r/0-500.jpg"
    assert front.is_front and not disc.is_front


def test_lidarr_no_results_and_changed_format(http):
    http.answers = [ok([]), ok([{"something": "else"}])]
    assert LidarrRetriever().search_album_candidates("", "x") == []
    with pytest.raises(RetrieverDataError):
        LidarrRetriever().search_album_candidates("", "x")


def test_lidarr_retries_random_server_errors(http, monkeypatch):
    monkeypatch.setattr(lidarr, "RETRY_DELAY", 0)
    error = (500, {"error": "Internal server error"}, {})
    http.answers = [error, error, ok([lidarr_album("Von", "Cover")])]
    assert len(LidarrRetriever().search_album_candidates("", "Von")) == 1
    http.answers = [error] * 3
    with pytest.raises(RetrieverAPIError):
        LidarrRetriever().search_album_candidates("", "Von")


def test_lidarr_searches_without_filter_if_the_artist_is_not_matched(http):
    http.answers = [ok([]), ok([lidarr_album("Takk…", "Cover"), lidarr_album("Ágætis byrjun", "Cover"),
                                lidarr_album("Ný batterí", "Cover")])]
    candidates = LidarrRetriever().search_album_candidates("sigur ros", "ny batteri")
    assert candidates[0].album_name == "Ný batterí"
    assert "artist" not in http.calls[1][2]["params"]
