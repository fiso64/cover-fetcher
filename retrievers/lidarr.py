# retrievers/lidarr.py
import logging
import re
import threading
import time
import unicodedata
from typing import Any, Dict, List, Optional

from .base_retriever import (
    AbstractImageRetriever, AlbumCandidate, PotentialImage, ImageResult,
    RetrieverAPIError, RetrieverDataError, RetrieverInputError
)

logger = logging.getLogger(__name__)

# The metadata server behind the Lidarr app: MusicBrainz data, with images from the Cover Art Archive.
SEARCH_URL = "https://api.lidarr.audio/api/v0.4/search"
# Generous, because the server can rank an exact match low (e.g. "( )" by Sigur Rós)
SEARCH_LIMIT = 100
# The server randomly answers with an error 500, and correctly when asked again.
MAX_TRIES = 3
RETRY_DELAY = 0.5

# Links are to the 1200px version. Without the suffix, it's the original.
CAA_URL_PATTERN = re.compile(r"^(https://coverartarchive\.org/release/[^/]+/\d+)-1200\.jpg$")

def _normalized(text: str) -> str:
    """Ignores case, accents and punctuation (unless there is nothing else)."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "", text) or re.sub(r"\s+", "", text)

class LidarrRetriever(AbstractImageRetriever):
    service_name = "Lidarr"

    def _search(self, query: str, artist: Optional[str],
                cancel_event: Optional[threading.Event]) -> Optional[List[Dict[str, Any]]]:
        """Returns None if cancelled."""
        params = {"type": "album", "query": query, "limit": SEARCH_LIMIT}
        if artist:
            params["artist"] = artist
        for tries_left in reversed(range(MAX_TRIES)):
            try:
                return self._make_generic_json_request(
                    url=SEARCH_URL, params=params, cancel_event=cancel_event, timeout=20,
                    request_context=f"Lidarr album search for '{query}'"
                )
            except RetrieverAPIError as e:
                if not tries_left or (e.status_code or 0) < 500:
                    raise
            time.sleep(RETRY_DELAY)

    def search_album_candidates(self, artist: str, album: str,
                                cancel_event: Optional[threading.Event] = None) -> List[AlbumCandidate]:
        artist, album = (artist or "").strip(), (album or "").strip()
        if not artist and not album:
            raise RetrieverInputError("Both artist and album search terms are empty for Lidarr search.")

        data = self._search(album or artist, artist if album else None, cancel_event)
        if data == [] and artist and album:
            # The artist filter is strict, even about accents. A plain search isn't.
            data = self._search(f"{artist} {album}", None, cancel_event)
        if data is None: # Cancelled
            return []

        try:
            candidates = [
                AlbumCandidate(
                    identifier=item["id"],
                    album_name=item["title"],
                    artist_name=", ".join(a["artistname"] for a in item["artists"]),
                    source_service=self.service_name,
                    extra_data={"images": [(i["CoverType"], i["remoteUrl"]) for i in item["images"]]}
                )
                for item in data if item["images"]
            ]
        except (KeyError, TypeError) as e:
            raise RetrieverDataError("Lidarr's search response has an unexpected format.", original_exception=e, url=SEARCH_URL) from e

        if album:
            candidates.sort(key=lambda c: _normalized(c.album_name) != _normalized(album)) # Stable
        logger.info(f"[{self.service_name}] Found {len(candidates)} album candidates for '{album}' by '{artist}'.")
        return candidates

    def list_potential_images(self, candidate: AlbumCandidate,
                              cancel_event: Optional[threading.Event] = None) -> List[PotentialImage]:
        images = []
        for cover_type, url in candidate.extra_data["images"]:
            match = CAA_URL_PATTERN.match(url)
            full_url = f"{match.group(1)}.jpg" if match else url
            images.append(PotentialImage(
                identifier=full_url,
                thumbnail_url=f"{match.group(1)}-500.jpg" if match else url,
                full_image_url=full_url,
                source_candidate=candidate,
                is_front=cover_type == "Cover",
                original_type=cover_type
            ))
        return images

    def resolve_image_details(self, potential_image: PotentialImage,
                              cancel_event: Optional[threading.Event] = None) -> Optional[ImageResult]:
        width, height = self.get_image_dimensions(potential_image.full_image_url, cancel_event=cancel_event)
        if not width or not height:
            return None
        return ImageResult.from_potential_image(potential_image, width, height)
