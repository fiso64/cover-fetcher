# retrievers/bandcamp.py
import logging
import threading
from typing import List, Optional

from .base_retriever import (
    AbstractImageRetriever, AlbumCandidate, PotentialImage, ImageResult, RetrieverDataError, RetrieverInputError
)

logger = logging.getLogger(__name__)

# The search behind the search box on bandcamp.com. The HTML search page sits behind a bot check.
SEARCH_URL = "https://bandcamp.com/api/bcsearch_public_api/1/autocomplete_elastic"
IMAGE_URL = "https://f4.bcbits.com/img/a{art_id}_{size}.jpg"
SIZE_ORIGINAL = 0
SIZE_THUMBNAIL = 2  # 350px

class BandcampRetriever(AbstractImageRetriever):
    service_name = "Bandcamp"

    def search_album_candidates(self, artist: str, album: str,
                                cancel_event: Optional[threading.Event] = None) -> List[AlbumCandidate]:
        query = " ".join(f"{album or ''} {artist or ''}".split())
        if not query:
            raise RetrieverInputError("Both artist and album search terms are empty for Bandcamp search.")

        data = self._make_generic_json_request(
            url=SEARCH_URL,
            json_body={"search_text": query, "search_filter": "a", "full_page": True, "fan_id": None},
            cancel_event=cancel_event,
            request_context=f"Bandcamp album search for '{query}'"
        )
        if data is None: # Cancelled
            return []

        try:
            results = data["auto"]["results"]
            candidates = [
                AlbumCandidate(
                    identifier=item["item_url_path"],
                    album_name=item["name"],
                    artist_name=item["band_name"],
                    source_service=self.service_name,
                    extra_data={"art_id": item["art_id"]}
                )
                for item in results if item["type"] == "a" and item["art_id"]
            ]
        except (KeyError, TypeError) as e:
            raise RetrieverDataError("Bandcamp's search response has an unexpected format.", original_exception=e, url=SEARCH_URL) from e

        logger.info(f"[{self.service_name}] Found {len(candidates)} album candidates for '{query}'.")
        return candidates

    def list_potential_images(self, candidate: AlbumCandidate,
                              cancel_event: Optional[threading.Event] = None) -> List[PotentialImage]:
        art_id = candidate.extra_data["art_id"]
        full_url = IMAGE_URL.format(art_id=art_id, size=SIZE_ORIGINAL)
        return [PotentialImage(
            identifier=full_url,
            thumbnail_url=IMAGE_URL.format(art_id=art_id, size=SIZE_THUMBNAIL),
            full_image_url=full_url,
            source_candidate=candidate,
            extra_data={'album_page_url': candidate.identifier}
        )]

    def resolve_image_details(self, potential_image: PotentialImage, 
                              cancel_event: Optional[threading.Event] = None) -> Optional[ImageResult]:
        if potential_image.source_candidate.source_service != self.service_name:
             logger.error(f"[{self.service_name}] Non-Bandcamp PotentialImage passed to resolve_image_details.")
             return None
        if self._check_cancelled(cancel_event, "before starting resolve_image_details"):
            return None

        logger.debug(f"[{self.service_name}] Resolving details for Bandcamp image: {potential_image.full_image_url}")
        
        width, height = super().get_image_dimensions(potential_image.full_image_url,
                                                     cancel_event=cancel_event)
        
        if self._check_cancelled(cancel_event, f"after get_image_dimensions for {potential_image.full_image_url}"):
            return None

        if width and height and width > 0 and height > 0:
            logger.debug(f"[{self.service_name}] Resolved dimensions for {potential_image.full_image_url}: {width}x{height}")
            return ImageResult.from_potential_image(
                potential_image=potential_image,
                full_width=width,
                full_height=height
            )
        else:
            if not self._check_cancelled(cancel_event, "at end of resolve_image_details (failed to get dimensions)"):
                 logger.warning(f"[{self.service_name}] Could not get dimensions for Bandcamp image: {potential_image.full_image_url}.")
            return None
