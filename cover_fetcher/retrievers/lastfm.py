# retrievers/lastfm.py
import json
import logging
import re
import threading
from typing import Any, Dict, List, Optional

from .base_retriever import (
    AbstractImageRetriever, AlbumCandidate, PotentialImage, ImageResult,
    RetrieverAPIError, RetrieverDataError, RetrieverError, RetrieverInputError
)
from cover_fetcher.utils.config import USER_CONFIG

logger = logging.getLogger(__name__)

API_URL = "https://ws.audioscrobbler.com/2.0/"
SEARCH_LIMIT = 50
ERROR_NOT_FOUND = 6
ERRORS_BAD_KEY = (10, 26) # Invalid, suspended

IMAGE_URL_PATTERN = re.compile(r"^(https://lastfm\.freetls\.fastly\.net/i/u/)(?:[^/]+/)?([^/]+)$")
PLACEHOLDER_IMAGE_HASH = "c6f59c1e5e7240a4c0d427abd71f3dbb"

class LastFmRetriever(AbstractImageRetriever):
    """Uses the official API, as the website sits behind a bot check. Needs an API key in the user's config."""
    service_name = "Last.fm"

    def __init__(self):
        super().__init__()
        self.api_key = USER_CONFIG.get("lastfm_key")

    def _call(self, method: str, cancel_event: Optional[threading.Event], **params: Any) -> Optional[Dict[str, Any]]:
        """Returns None if cancelled or if nothing was found."""
        try:
            data = self._make_generic_json_request(
                url=API_URL,
                params={"method": method, "api_key": self.api_key, "format": "json", **params},
                cancel_event=cancel_event,
                request_context=f"Last.fm {method}"
            )
        except RetrieverAPIError as e:
            try:
                data = json.loads(e.response_text)
                data["error"]
            except (TypeError, ValueError, KeyError):
                raise e

        if data is not None and "error" in data:
            if data["error"] == ERROR_NOT_FOUND:
                return None
            if data["error"] in ERRORS_BAD_KEY:
                raise RetrieverError("Last.fm rejected the API key. Check lastfm_key in the config file.")
            raise RetrieverAPIError(f"Last.fm: {data.get('message', 'unknown error')}")
        return data

    def search_album_candidates(self, artist: str, album: str,
                                cancel_event: Optional[threading.Event] = None) -> List[AlbumCandidate]:
        if not self.api_key:
            raise RetrieverError("Last.fm requires an API key (lastfm_key in the config file).")
        artist, album = (artist or "").strip(), (album or "").strip()
        if not album and not artist:
            raise RetrieverInputError("Both artist and album search terms are empty for Last.fm search.")

        albums: List[Dict[str, Any]] = []
        try:
            # The search ignores artists, so it can miss albums with a common name. Ask for the exact one first.
            if album and artist:
                info = self._call("album.getinfo", cancel_event, artist=artist, album=album, autocorrect=1)
                if info:
                    albums.append(info["album"])
            found = self._call("album.search", cancel_event, album=album or artist, limit=SEARCH_LIMIT)
            if found:
                matches = found["results"]["albummatches"]["album"]
                # Stable sort: the right artist first, otherwise as ranked by Last.fm
                albums += sorted(matches, key=lambda a: bool(artist) and a["artist"].lower() != artist.lower())

            candidates: Dict[str, AlbumCandidate] = {}
            for item in albums:
                image_urls = self._image_urls(item.get("image") or [])
                if image_urls and item["url"] not in candidates:
                    candidates[item["url"]] = AlbumCandidate(
                        identifier=item["url"],
                        album_name=item["name"],
                        artist_name=item["artist"],
                        source_service=self.service_name,
                        extra_data=image_urls
                    )
        except (KeyError, TypeError, AttributeError) as e:
            raise RetrieverDataError("Last.fm's response has an unexpected format.", original_exception=e, url=API_URL) from e

        if self._check_cancelled(cancel_event, "after Last.fm search"):
            return []
        logger.info(f"[{self.service_name}] Found {len(candidates)} album candidates for '{album}' by '{artist}'.")
        return list(candidates.values())

    @staticmethod
    def _image_urls(images: List[Dict[str, str]]) -> Optional[Dict[str, str]]:
        """The API links scaled-down versions of one image; the same address also serves other sizes."""
        for image in images:
            match = IMAGE_URL_PATTERN.match(image.get("#text") or "")
            if match and PLACEHOLDER_IMAGE_HASH not in match.group(2):
                base, filename = match.groups()
                return {"thumbnail_url": f"{base}300x300/{filename}", "full_image_url": f"{base}o/{filename}"}
        return None

    def list_potential_images(self, candidate: AlbumCandidate,
                              cancel_event: Optional[threading.Event] = None) -> List[PotentialImage]:
        full_url = candidate.extra_data["full_image_url"]
        return [PotentialImage(
            identifier=full_url,
            thumbnail_url=candidate.extra_data["thumbnail_url"],
            full_image_url=full_url,
            source_candidate=candidate
        )]

    def resolve_image_details(self, potential_image: PotentialImage,
                              cancel_event: Optional[threading.Event] = None) -> Optional[ImageResult]:
        width, height = self.get_image_dimensions(potential_image.full_image_url, cancel_event=cancel_event)
        if not width or not height:
            return None
        return ImageResult.from_potential_image(potential_image, width, height)
