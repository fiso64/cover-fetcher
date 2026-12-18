# core/service_state.py
"""What is known about one service during a search: its images, progress and status. UI-independent."""
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Dict, List, NamedTuple, Optional, Union

from cover_fetcher.core.dimensions import Match, MinDimensions
from cover_fetcher.services.models import ImageResult, PotentialImage


class Phase(Enum):
    READY = auto()       # nothing going on; images, if any, are available
    SEARCHING = auto()   # looking for the album
    FETCHING = auto()    # album found, no image yet
    DISPLAYING = auto()  # images are coming in
    ENDED = auto()       # over, with a message saying why


class Counts(NamedTuple):
    visible: int
    pending: int    # hidden until their dimensions are known
    too_small: int


@dataclass
class ServiceImage:
    potential: PotentialImage
    resolved: Optional[ImageResult] = None

    @property
    def best(self) -> Union[PotentialImage, ImageResult]:
        return self.resolved or self.potential


# Messages that already say everything; image counts would only confuse.
_MESSAGES_WITHOUT_COUNTS = ("Album not found", "Error", "No images found.")


@dataclass
class ServiceState:
    name: str
    min_dimensions: MinDimensions = field(default_factory=MinDimensions)
    phase: Phase = Phase.READY
    message: str = ""
    has_more: bool = False
    is_loading_more: bool = False
    images: Dict[Any, ServiceImage] = field(default_factory=dict)  # by PotentialImage.identifier, in arrival order

    # --- Queries ---

    @property
    def is_busy(self) -> bool:
        return self.is_loading_more or self.phase in (Phase.SEARCHING, Phase.FETCHING, Phase.DISPLAYING)

    @property
    def is_error(self) -> bool:
        return self.message.startswith("Error")

    @property
    def can_load_more(self) -> bool:
        return self.has_more and not self.is_loading_more and bool(self.images)

    def match(self, image: ServiceImage) -> Match:
        return self.min_dimensions.match(image.resolved)

    @property
    def visible_images(self) -> List[ServiceImage]:
        return [image for image in self.images.values() if self.match(image) is Match.OK]

    @property
    def counts(self) -> Counts:
        matches = [self.match(image) for image in self.images.values()]
        return Counts(*(matches.count(m) for m in (Match.OK, Match.PENDING, Match.TOO_SMALL)))

    @property
    def status_text(self) -> str:
        counts = self._counts_text()
        if not self.message:
            return f"Images available {counts}" if counts else ""
        return f"{self.message} {counts}".strip()

    def _counts_text(self) -> str:
        if not self.images or any(m in self.message for m in _MESSAGES_WITHOUT_COUNTS):
            return ""
        visible, pending, too_small = self.counts
        parts = []
        if visible or not self.message:
            parts.append(f"{visible} visible")
        if pending:
            parts.append(f"{pending} pending")
        if too_small:
            parts.append(f"{too_small} filtered")
        return f"({', '.join(parts)})" if parts else ""

    # --- Transitions ---

    def _set(self, phase: Phase, message: str = "") -> None:
        self.phase, self.message = phase, message

    def reset(self) -> None:
        self._set(Phase.READY)
        self.images.clear()
        self.has_more = self.is_loading_more = False

    def start_searching(self) -> None:
        if not self.is_error:
            self._set(Phase.SEARCHING, "Searching...")

    def album_search_succeeded(self, num_candidates: int) -> None:
        if num_candidates > 0:
            plural = "" if num_candidates == 1 else "s"
            self._set(Phase.FETCHING, f"Found {num_candidates} candidate{plural}. Fetching images...")
        else:
            self._set(Phase.ENDED, "Album not found.")
            self.has_more = self.is_loading_more = False

    def add_image(self, potential: PotentialImage) -> bool:
        """Returns False if the image was already known."""
        is_new = potential.identifier not in self.images
        if is_new:
            self.images[potential.identifier] = ServiceImage(potential)
        if self.phase in (Phase.READY, Phase.FETCHING):
            self._set(Phase.DISPLAYING, "Displaying images...")
        return is_new

    def resolve_image(self, result: ImageResult) -> bool:
        """Returns False if the image is unknown."""
        image = self.images.get(result.source_potential_image_identifier)
        if image:
            image.resolved = result
        return image is not None

    def start_loading_more(self) -> None:
        self.is_loading_more = True

    def stop_loading_more(self) -> None:
        self.is_loading_more = False

    def batch_finished(self, has_more: bool = False, cancelled: bool = False, error: Optional[str] = None) -> None:
        self.has_more = has_more and not cancelled and not error
        self.is_loading_more = False
        if error:
            self._set(Phase.ENDED, error)
        elif cancelled:
            self._set(Phase.ENDED, "Batch cancelled." if self.images else "Search cancelled.")
        elif not self.images:
            self._set(Phase.ENDED, "No images found.")
        else:
            self._set(Phase.READY)

    def cancel_requested(self) -> None:
        """The user cancelled. Services past the album search report back through `batch_finished` instead."""
        if self.phase is Phase.SEARCHING:
            self._set(Phase.ENDED, "Search cancelled.")
            self.is_loading_more = False

    def all_searches_concluded(self) -> None:
        """Every service is done; settle anything still waiting for news."""
        counts = self.counts
        if not (self.phase is Phase.SEARCHING or self.is_loading_more or counts.pending):
            return
        self.is_loading_more = False
        if not self.images:
            self._set(Phase.ENDED, "No images found.")
        elif not counts.visible and not counts.pending:
            self._set(Phase.ENDED, "No matching images.")
