# ui/main_window.py
import logging
import copy
import os
import sys
import pathlib
import shiboken6
from typing import Dict, List, Optional, Union, Tuple, Any, TYPE_CHECKING

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QCheckBox, QScrollArea, QMessageBox,
    QFileDialog, QSizePolicy, QFormLayout, QDialog, QFrame, QMenu
)
from PySide6.QtCore import Qt, QTimer, Signal, Slot, QUrl, QByteArray, QSettings, QObject, QThread, QMetaObject, Q_ARG, QSize, QPoint # Added Q_ARG, QSize
from PySide6.QtGui import QKeySequence, QShortcut, QDesktopServices, QFont, QFontMetrics, QPixmap, QColor, QMouseEvent # Added QPixmap, QColor, QMouseEvent
from PySide6.QtCore import QThread, Signal

from .theme_manager import apply_app_theme_and_custom_styles, apply_theme_tweaks_windows
from .notifications import NotificationManager, DEFAULT_TIMEOUT_MS
from utils.config import get_user_downloads_folder, save_user_config, USER_CONFIG, DEFAULT_CONFIG
from core import saving
from core.dimensions import MinDimensions, parse_min_dimensions
from core.service_state import ServiceState
from core.session import SearchSession, ServicesConfig, SessionError, complete_services_config
from services.image_fetcher import ImageFetcher
from services.models import PotentialImage, ImageResult
from .settings_dialog import SettingsDialog
from .components import (
    ServiceImageSection, ScrollableImageRow,
    DEFAULT_FONT_FAMILY, FONT_SIZE_NORMAL, FONT_SIZE_LARGE, FONT_SIZE_SMALL,
    get_font, ServiceToggleButtonBar, ImageFrame, THUMBNAIL_CORNER_RADIUS, RoundedImageDisplayWidget # Added ImageFrame, THUMBNAIL_CORNER_RADIUS, RoundedImageDisplayWidget
)
from services.worker import (
    CMD_Search,
    EVT_PotentialImageFound,
    EVT_ImageResolved,
    EVT_ServiceBatchSucceeded,
    EVT_ServiceBatchCancelled,
    EVT_ServiceBatchErrored,
    EVT_ServiceError,
    EVT_AllSearchesConcluded,
)

logger = logging.getLogger(__name__)

DOWNLOAD_NOTIFICATION_PREFIX = "download_op_"

EVENT_QUEUE_POLL_INTERVAL_MS = 100

# Helper class for displaying current album art
class _CurrentArtWidget(RoundedImageDisplayWidget):
    openImageRequested = Signal()
    openFolderRequested = Signal()
    setPathRequested = Signal()
    closeWidgetRequested = Signal()

    def __init__(self, render_size: QSize, parent: Optional[QWidget] = None):
        super().__init__(render_size, parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        
    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            self.openImageRequested.emit()
        super().mousePressEvent(event)

    def _show_context_menu(self, pos: QPoint):
        menu = QMenu(self)
        
        set_path_action = menu.addAction("Set Image...")
        set_path_action.triggered.connect(self.setPathRequested.emit)
        
        folder_action = menu.addAction("Open Containing Folder")
        folder_action.triggered.connect(self.openFolderRequested.emit)

        menu.addSeparator()

        close_action = menu.addAction("Close Art Display")
        close_action.triggered.connect(self.closeWidgetRequested.emit)
        
        menu.popup(self.mapToGlobal(pos))

class ImageDownloaderWorker(QObject):
    download_completed = Signal(pathlib.Path, bool, str) 

    def __init__(self, image_url: str, path: pathlib.Path, image_fetcher: ImageFetcher, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.image_url = image_url
        self.path = path
        self.image_fetcher = image_fetcher

    @Slot()
    def run(self):
        # Add a cancellation check if you implement a cancel mechanism for ImageDownloaderWorker
        # if self._is_cancelled:
        #     logger.debug(f"[ImageDownloaderWorker] Run called on cancelled worker for {self.image_url}")
        #     return

        try:
            if not self.image_url:
                self.download_completed.emit(self.path, False, "Image URL is empty.")
                return
            if not self.image_fetcher:
                self.download_completed.emit(self.path, False, "Image fetcher service not available for download.")
                return

            logger.info(f"[ImageDownloaderWorker] Requesting image data for download: {self.image_url} via ImageFetcher.")
            QMetaObject.invokeMethod(
                self.image_fetcher,
                "request_image_data",
                Qt.QueuedConnection,
                Q_ARG(str, self.image_url),
                Q_ARG(QObject, self),
                Q_ARG(str, "on_download_data_ready"),
                Q_ARG(str, "on_download_error"),
                Q_ARG(int, 120)  # Timeout for downloads, e.g., 120 seconds
            )
        except Exception as e: # Catch issues invoking the method
            logger.error(f"[ImageDownloaderWorker] Unexpected error during request_image_data invocation for ({self.image_url}): {e}", exc_info=True)
            # if not self._is_cancelled:
            self.download_completed.emit(self.path, False, f"An unexpected error occurred initiating image download: {str(e)}")

            logger.error(f"[ImageDownloaderWorker] Unexpected error during image download process: {e}", exc_info=True)
            self.download_completed.emit(self.path, False, f"An unexpected error occurred: {str(e)}")

    @Slot(QUrl, QByteArray)
    def on_download_data_ready(self, url: QUrl, image_data_qba: QByteArray):
        # Add cancellation check here if implemented
        # if self._is_cancelled: return
        if url.toString() != self.image_url:
            logger.warning(f"[ImageDownloaderWorker] Data ready for unexpected URL {url.toString()} (expected {self.image_url}). Ignoring.")
            return

        try:
            image_bytes = image_data_qba.data()
            if image_bytes:
                with open(self.path, 'wb') as f:
                    f.write(image_bytes)
                logger.info(f"[ImageDownloaderWorker] Image (fetched via ImageFetcher) saved to {self.path}")
                self.download_completed.emit(self.path, True, "")
            else:
                logger.error(f"[ImageDownloaderWorker] ImageFetcher returned no data for {self.image_url} for saving.")
                self.download_completed.emit(self.path, False, f"No image data received for {self.image_url}.")
        except IOError as e:
            logger.error(f"[ImageDownloaderWorker] File error saving image to {self.path}: {e}")
            self.download_completed.emit(self.path, False, f"File system error: {str(e)}")
        except Exception as e:
            logger.error(f"[ImageDownloaderWorker] Unexpected error writing image to {self.path}: {e}", exc_info=True)
            self.download_completed.emit(self.path, False, f"An unexpected error occurred while saving: {str(e)}")

    @Slot(QUrl, str)
    def on_download_error(self, url: QUrl, error_message: str):
        # Add cancellation check here if implemented
        # if self._is_cancelled: return
        if url.toString() != self.image_url:
            logger.warning(f"[ImageDownloaderWorker] Error for unexpected URL {url.toString()} (expected {self.image_url}): {error_message}. Ignoring.")
            return

        logger.error(f"[ImageDownloaderWorker] ImageFetcher failed to retrieve image data for {self.image_url} for saving. Error: {error_message}")
        self.download_completed.emit(self.path, False, f"Failed to download image data for {self.image_url}: {error_message}")

class MainWindow(QMainWindow):
    # pass
    def __init__(self,
                 initial_ui_config_from_cli: Dict,
                 initial_search_payload_for_worker: Optional[CMD_Search] = None, # Updated type hint
                 parent: Optional[QWidget] = None):
        super().__init__(parent)

        self.session_config = USER_CONFIG.copy()
        self.session_config.update(initial_ui_config_from_cli)

        self.setWindowTitle("Cover Fetcher")
        self.setGeometry(0, 0, 1050, 850) 
        self.setMinimumSize(300, 300)

        self.session = SearchSession(
            services=complete_services_config(self.session_config.get("services", DEFAULT_CONFIG["services"])),
            min_dimensions=MinDimensions.from_config(self.session_config.get("min_width"), self.session_config.get("min_height")),
        )

        # Calculate max width for service name labels for alignment
        _font_for_calc = get_font(FONT_SIZE_LARGE, weight=QFont.Bold)
        _fm = QFontMetrics(_font_for_calc)
        self.max_service_name_pixel_width = 0
        # Use DEFAULT_CONFIG["services"] as it contains all potential service names
        for service_name, _ in DEFAULT_CONFIG.get("services", []):
            width = _fm.horizontalAdvance(service_name)
            if width > self.max_service_name_pixel_width:
                self.max_service_name_pixel_width = width
        self.max_service_name_pixel_width += 12 # Add a small padding
        
        screen_geo = QApplication.primaryScreen().geometry()
        self.move(screen_geo.center() - self.rect().center())

        self.service_sections: Dict[str, ServiceImageSection] = {}

        # Global Image Fetcher Setup
        self.image_fetcher_thread = QThread(self) # Parent QThread to MainWindow for lifetime management
        self.image_fetcher_thread.setObjectName("GlobalImageFetcherThread")
        self.image_fetcher = ImageFetcher() # Create without parent, will be moved
        self.image_fetcher.moveToThread(self.image_fetcher_thread)

        # Connect signals for initialization and quitting
        self.image_fetcher_thread.started.connect(self.image_fetcher.initialize_manager)
        # self.image_fetcher_thread.finished.connect(self.image_fetcher.quit_manager) # If ImageFetcher needs cleanup before thread stops
        self.image_fetcher_thread.finished.connect(self.image_fetcher.deleteLater) # Ensure ImageFetcher is deleted when thread finishes
        self.image_fetcher_thread.start()
        logger.info("[GUI] Global ImageFetcher thread started.")
        # The ImageFetcher instance is now ready to receive requests via signals/slots on its thread.

        # self.current_download_progress_dialog: Optional[QDialog] = None # Replaced by notification manager
        self.notification_manager = NotificationManager(self)
        self.active_download_notifications: Dict[str, str] = {} # path_str -> notification_id

        self.download_thread: Optional[QThread] = None
        self.current_download_worker: Optional[ImageDownloaderWorker] = None
        self.settings_dialog: Optional[SettingsDialog] = None

        # Members for current album art display
        self.current_album_art_path: Optional[str] = self.session_config.get("current_album_art_path")
        self.current_art_display_container: Optional[QWidget] = None
        self.current_art_image_widget: Optional[MainWindow._CurrentArtWidget] = None
        self.current_art_dimensions_label: Optional[QLabel] = None
        self.CURRENT_ART_IMAGE_SIZE = QSize(120, 120) # Define image display size
        self._is_initiating_search = False # Guard against re-entrant search calls

        self._setup_ui_frames()

        self.front_only_var_checkbox.setChecked(self.session_config.get("front_only", DEFAULT_CONFIG["front_only"]))

        self._render_service_sections()

        if initial_search_payload_for_worker:
            logger.info("[GUI] CLI auto-search detected.")
            if initial_search_payload_for_worker.artist:
                self.artist_entry.setText(initial_search_payload_for_worker.artist)
            self.album_entry.setText(initial_search_payload_for_worker.album)

        self.event_poll_timer = QTimer(self)
        self.event_poll_timer.timeout.connect(self._poll_event_queue)
        self.event_poll_timer.start(EVENT_QUEUE_POLL_INTERVAL_MS)

        # For Enter/Return key presses, we want to cancel ongoing search
        QShortcut(QKeySequence(Qt.Key_Return), self, lambda: self._on_load_images_click(cancel_if_ongoing=True))
        QShortcut(QKeySequence(Qt.Key_Enter), self, lambda: self._on_load_images_click(cancel_if_ongoing=True))
        QShortcut(QKeySequence("Alt+D"), self, lambda: (self.album_entry.setFocus(), self.album_entry.selectAll()))
        QShortcut(QKeySequence(Qt.Key_Escape), self, self._handle_escape_key)
        QShortcut(QKeySequence("Ctrl+P"), self, self._show_settings_dialog) # Added settings shortcut
        QShortcut(QKeySequence("Ctrl+I"), self, self._handle_current_art_set_path) # Shortcut to set current image
        QShortcut(QKeySequence("Ctrl+W"), self, self.close) # Added close shortcut


        try:
            self.session.start(initial_search_payload_for_worker)
        except SessionError as e:
            QMessageBox.critical(self, "Worker Error", str(e))
        self._update_search_buttons()
        self._refresh_section_statuses()

        # Load and display current album art if path is provided
        if self.current_album_art_path:
            self._load_and_display_current_album_art(set_min_dimensions=False)

        if self.session.min_dimensions.is_active:
            self.min_dims_entry.setText(str(self.session.min_dimensions))

        self.album_entry.setFocus()

    def _show_settings_dialog(self):
        if self.settings_dialog is None or not self.settings_dialog.isVisible():
            self.settings_dialog = SettingsDialog(self)
            if sys.platform == "win32":
                apply_theme_tweaks_windows(self.settings_dialog, self.session_config.get("theme", DEFAULT_CONFIG.get("theme", "auto")))
            if self.settings_dialog.exec() == QDialog.Accepted:
                logger.info("[GUI] Settings dialog accepted. Reloading relevant session config from USER_CONFIG.")
                # Store old theme and thumbnail_size before updating session_config to detect change
                old_theme = self.session_config.get("theme", DEFAULT_CONFIG.get("theme", "auto"))
                old_thumbnail_size = self.session_config.get("thumbnail_size", DEFAULT_CONFIG.get("thumbnail_size"))

                self.session_config.update(USER_CONFIG)
                self.front_only_var_checkbox.setChecked(self.session_config.get("front_only", DEFAULT_CONFIG["front_only"]))

                # Apply theme if it has changed
                new_theme = self.session_config.get("theme", DEFAULT_CONFIG.get("theme", "auto"))
                new_thumbnail_size = self.session_config.get("thumbnail_size", DEFAULT_CONFIG.get("thumbnail_size"))
                if old_theme != new_theme:
                    logger.info(f"[GUI] Theme changed from '{old_theme}' to '{new_theme}'. Re-applying theme and styles.")
                    apply_app_theme_and_custom_styles(new_theme)
                    if sys.platform == "win32":
                        apply_theme_tweaks_windows(self, new_theme)

                # Re-render service sections if thumbnail size changed
                if old_thumbnail_size != new_thumbnail_size:
                    logger.info(f"[GUI] Thumbnail size changed from {old_thumbnail_size} to {new_thumbnail_size}. Forcing re-render of service sections.")
                    self._render_service_sections(force_recreate=True) 

            self.settings_dialog = None

    def closeEvent(self, event):
        logger.info("[GUI] Main window closing. Initiating worker shutdown.")
        self.event_poll_timer.stop() 

        self.session.close()

        if self.download_thread and self.download_thread.isRunning():
            logger.info("[GUI] closeEvent: Requesting download thread to quit.")
            self.download_thread.quit()
            if not self.download_thread.wait(1000): 
                logger.warning("[GUI] closeEvent: Download thread did not finish in time. It might be terminated.")

        # Shutdown global ImageFetcher thread
        if self.image_fetcher_thread and self.image_fetcher_thread.isRunning():
            logger.info("[GUI] closeEvent: Requesting global ImageFetcher thread to quit.")
            # If ImageFetcher had a quit_manager slot for pre-quit cleanup:
            # QMetaObject.invokeMethod(self.image_fetcher, "quit_manager", Qt.QueuedConnection)
            self.image_fetcher_thread.quit()
            if not self.image_fetcher_thread.wait(2000): # Wait up to 2 seconds
                logger.warning("[GUI] closeEvent: Global ImageFetcher thread did not finish in time. It may be terminated abruptly.")
            else:
                logger.info("[GUI] Global ImageFetcher thread finished.")
        
        logger.info("[GUI] Worker shutdown process complete.")
        super().closeEvent(event)

    def _handle_escape_key(self):
        if self.session.is_searching:
            logger.info("[GUI] Escape pressed during active search, cancelling search.")
            self._on_cancel_search_click()
        self.close() 


    def _setup_ui_frames(self):
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(10)

        # --- Top section: Controls on Left, Current Art on Right ---
        top_section_hbox_widget = QWidget()
        top_section_hbox_layout = QHBoxLayout(top_section_hbox_widget)
        top_section_hbox_layout.setContentsMargins(0,0,0,0)
        top_section_hbox_layout.setSpacing(10)

        # --- Left Controls Group (Vertical Box) ---
        left_controls_vbox_widget = QWidget()
        left_controls_vbox_layout = QVBoxLayout(left_controls_vbox_widget)
        left_controls_vbox_layout.setContentsMargins(0,0,0,0)
        left_controls_vbox_layout.setSpacing(10) # Spacing between input_group, service_bar, etc.

        INPUT_WIDGET_HEIGHT = 36
        ACTION_BUTTON_WIDTH = 100
        input_group = QWidget()
        input_layout = QHBoxLayout(input_group)
        input_layout.setContentsMargins(0,0,0,0)
        input_layout.setSpacing(10)

        self.artist_entry = QLineEdit()
        self.artist_entry.setFont(get_font(FONT_SIZE_LARGE, weight=QFont.Bold))
        self.artist_entry.setPlaceholderText("Artist (Optional)")
        self.artist_entry.setFixedHeight(INPUT_WIDGET_HEIGHT)
        input_layout.addWidget(self.artist_entry, 1) 

        self.album_entry = QLineEdit()
        self.album_entry.setFont(get_font(FONT_SIZE_LARGE, weight=QFont.Bold))
        self.album_entry.setPlaceholderText("Album")
        self.album_entry.setFixedHeight(INPUT_WIDGET_HEIGHT)
        input_layout.addWidget(self.album_entry, 1)

        self.min_dims_entry = QLineEdit()
        self.min_dims_entry.setFont(get_font(FONT_SIZE_LARGE)) # Smaller font for this field
        self.min_dims_entry.setPlaceholderText("Min. Width")
        self.min_dims_entry.setFixedHeight(INPUT_WIDGET_HEIGHT)
        self.min_dims_entry.setMaximumWidth(112) # Max width for the dims input
        self.min_dims_entry.textChanged.connect(self._on_min_dimensions_changed)
        input_layout.addWidget(self.min_dims_entry, 0) # No stretch, fixed width
        
        self.load_button = QPushButton("Search")
        self.load_button.setFont(get_font(FONT_SIZE_NORMAL, weight=QFont.Bold))
        self.load_button.setFixedHeight(INPUT_WIDGET_HEIGHT)
        self.load_button.setFixedWidth(ACTION_BUTTON_WIDTH)
        self.load_button.clicked.connect(self._on_load_images_click) 
        input_layout.addWidget(self.load_button, 0)

        self.cancel_button = QPushButton("Cancel") 
        self.cancel_button.setFont(get_font(FONT_SIZE_NORMAL))
        self.cancel_button.setFixedHeight(INPUT_WIDGET_HEIGHT)
        self.cancel_button.setFixedWidth(ACTION_BUTTON_WIDTH)
        self.cancel_button.clicked.connect(self._on_cancel_search_click)
        self.cancel_button.setVisible(False) 
        input_layout.addWidget(self.cancel_button, 0)

        # For returnPressed in input fields, also cancel ongoing search
        self.artist_entry.returnPressed.connect(lambda: self._on_load_images_click(cancel_if_ongoing=True))
        self.album_entry.returnPressed.connect(lambda: self._on_load_images_click(cancel_if_ongoing=True))
        self.min_dims_entry.returnPressed.connect(lambda: self._on_load_images_click(cancel_if_ongoing=True))
        
        left_controls_vbox_layout.addWidget(input_group)


        # Container for ServiceToggleButtonBar and Settings Button
        service_bar_controls_container = QWidget()
        service_bar_controls_layout = QHBoxLayout(service_bar_controls_container)
        service_bar_controls_layout.setContentsMargins(0,0,0,0)
        service_bar_controls_layout.setSpacing(10) # Spacing between bar and button

        self.service_toggle_bar = ServiceToggleButtonBar(self)
        self.service_toggle_bar.populate_services(self.session.services)
        self.service_toggle_bar.serviceToggled.connect(self._handle_service_toggled_from_bar)
        self.service_toggle_bar.serviceOrderChanged.connect(self._handle_service_order_changed_from_bar)
        service_bar_controls_layout.addWidget(self.service_toggle_bar, 1) # Toggle bar takes up available space

        # Settings Button (Cogwheel)
        self.settings_button = QPushButton("⚙") # Unicode cogwheel
        settings_button_font = get_font(FONT_SIZE_LARGE + 1) # Slightly larger font for the icon
        self.settings_button.setFont(settings_button_font)
        BUTTON_DIAMETER = 28
        self.settings_button.setFixedSize(BUTTON_DIAMETER, BUTTON_DIAMETER)
        self.settings_button.setToolTip("Open Settings (Ctrl+P)")
        self.settings_button.clicked.connect(self._show_settings_dialog)
        self.settings_button.setStyleSheet(f"QPushButton {{ border-radius: {BUTTON_DIAMETER // 2}px; }}")
        self.settings_button.setStyleSheet(
            f"QPushButton {{"
            f"  border-radius: {BUTTON_DIAMETER // 2}px;"
            f"  padding: 1px;"  # Try small padding, or 0px
            f"  border: none;"   # Ensure no border is taking up space
            f"  text-align: center;" # Explicitly center
            f"}}"
        )
        
        service_bar_controls_layout.addWidget(self.settings_button, 0, Qt.AlignTop) # Align to top in case bar wraps

        left_controls_vbox_layout.addWidget(service_bar_controls_container)

        controls_widget = QWidget()
        controls_layout = QHBoxLayout(controls_widget)
        controls_layout.setContentsMargins(0,0,0,0)

        self.front_only_var_checkbox = QCheckBox("Front Covers Only")
        self.front_only_var_checkbox.setFont(get_font(FONT_SIZE_NORMAL))
        self.front_only_var_checkbox.toggled.connect(
            lambda checked: self._update_config_values_and_save("front_only", checked)
        )
        controls_layout.addWidget(self.front_only_var_checkbox)
        controls_layout.addStretch(1)
        
        left_controls_vbox_layout.addWidget(controls_widget)
        left_controls_vbox_layout.addStretch(1) # Pushes left controls to the top

        top_section_hbox_layout.addWidget(left_controls_vbox_widget, 1) # Left controls take available space (stretch = 1)

        # --- Right Side: Current Album Art Display ---
        self.current_art_display_container = QWidget()
        art_display_container_vbox_layout = QVBoxLayout(self.current_art_display_container)
        art_display_container_vbox_layout.setContentsMargins(0,0,0,0)
        art_display_container_vbox_layout.setSpacing(5) # Spacing between image and label
        art_display_container_vbox_layout.setAlignment(Qt.AlignTop | Qt.AlignHCenter)

        self.current_art_image_widget = _CurrentArtWidget(self.CURRENT_ART_IMAGE_SIZE, self) # Use _CurrentArtWidget directly
        # Placeholder for current art - using ImageFrame's static method for consistency
        raw_placeholder = QPixmap(self.CURRENT_ART_IMAGE_SIZE)
        raw_placeholder.fill(QColor(220, 220, 220)) # Slightly different placeholder color
        rounded_placeholder = ImageFrame._create_rounded_pixmap(raw_placeholder, THUMBNAIL_CORNER_RADIUS)
        self.current_art_image_widget.set_display_pixmap(rounded_placeholder)

        art_display_container_vbox_layout.addWidget(self.current_art_image_widget, 0, Qt.AlignHCenter)

        # Connect signals for _CurrentArtWidget here to ensure they are connected only once.
        self.current_art_image_widget.openImageRequested.connect(self._handle_current_art_open_image)
        self.current_art_image_widget.openFolderRequested.connect(self._handle_current_art_open_folder)
        self.current_art_image_widget.setPathRequested.connect(self._handle_current_art_set_path)
        self.current_art_image_widget.closeWidgetRequested.connect(self._handle_current_art_close_widget)

        self.current_art_dimensions_label = QLabel("No Art Loaded")
        self.current_art_dimensions_label.setFont(get_font(FONT_SIZE_SMALL))
        self.current_art_dimensions_label.setAlignment(Qt.AlignCenter)
        art_display_container_vbox_layout.addWidget(self.current_art_dimensions_label, 0, Qt.AlignHCenter)
        
        art_display_container_vbox_layout.addStretch(1) # Pushes art+label to the top of its container

        self.current_art_display_container.setFixedWidth(self.CURRENT_ART_IMAGE_SIZE.width() + 20) # Give some horizontal room
        self.current_art_display_container.setVisible(False) # Initially hidden

        top_section_hbox_layout.addWidget(self.current_art_display_container, 0, Qt.AlignTop) # Art display, no stretch, align top

        main_layout.addWidget(top_section_hbox_widget) # Add the HBox container to the main VBox

        self.results_scroll_area = QScrollArea()
        self.results_scroll_area.setObjectName("MainResultsScrollArea")
        self.results_scroll_area.setWidgetResizable(True)
        self.results_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results_scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.results_scroll_area.setFrameShape(QFrame.Shape.NoFrame) 

        self.scrollable_results_widget = QWidget() 
        self.results_layout = QVBoxLayout(self.scrollable_results_widget) 
        self.results_layout.setContentsMargins(5,5,5,5)
        self.results_layout.setSpacing(8)
        self.results_layout.setAlignment(Qt.AlignTop) 

        self.results_scroll_area.setWidget(self.scrollable_results_widget)
        main_layout.addWidget(self.results_scroll_area, 1) 

    def _create_service_section(self, state: ServiceState) -> ServiceImageSection:
        return ServiceImageSection(
            parent_widget=self.scrollable_results_widget,
            state=state,
            on_image_double_click_callback=self._on_image_double_click,
            on_load_more_callback=self._request_load_more,
            image_fetcher=self.image_fetcher,
            thumbnail_display_dimension=self.session_config.get("thumbnail_size", DEFAULT_CONFIG.get("thumbnail_size")),
            name_label_min_width=self.max_service_name_pixel_width
        )

    def _render_service_sections(self, force_recreate: bool = False):
        """Makes the sections match the session's enabled services and their order."""
        logger.info(f"[GUI] Rendering service sections. Force recreate: {force_recreate}. Configured services: {self.session.services}")
        if force_recreate:
            self.session.discard_results()

        old_sections = self.service_sections
        self.service_sections = {}
        for name, state in self.session.states.items():
            section = old_sections.get(name)
            if section and section.state is state:
                del old_sections[name]
            else:
                section = self._create_service_section(state)
            self.service_sections[name] = section

        for section in old_sections.values():
            self.results_layout.removeWidget(section)
            section.deleteLater()

        for section in self.service_sections.values():
            self.results_layout.removeWidget(section) # Re-adding puts it in the right order
            self.results_layout.addWidget(section)
            section.update_visual_state()

        self.scrollable_results_widget.adjustSize()
        self.results_scroll_area.updateGeometry()

    def _refresh_section_statuses(self):
        for section in self.service_sections.values():
            section.refresh_status()

    def _update_search_buttons(self):
        self.load_button.setVisible(not self.session.is_searching)
        self.cancel_button.setVisible(self.session.is_searching)

    def _on_min_dimensions_changed(self, text: str):
        parsed = parse_min_dimensions(text)
        is_valid = parsed is not None

        # Visually indicate validity (e.g., border color)
        style = "" # Default style
        if text: # Only apply error style if there's text and it's invalid
            if not is_valid:
                style = "border: 1px solid red;"
            else: # Valid non-empty
                style = "border: 1px solid green;" # Optional: green for valid
        self.min_dims_entry.setStyleSheet(style)


        if is_valid:
            if self.session.min_dimensions != parsed:
                logger.info(f"[GUI] Min dimensions filter changed to: {parsed!r}")
                self.session.set_min_dimensions(parsed)
                for section in self.service_sections.values():
                    section.refresh_all_frames()
        # If not valid but text is present, do nothing with the filter itself,
        # the red border indicates error. Previous valid filter remains active.

    def _handle_service_toggled_from_bar(self, service_name: str, is_enabled: bool):
        self._set_services([(name, is_enabled if name == service_name else enabled) for name, enabled in self.session.services])

    def _handle_service_order_changed_from_bar(self, new_services_config: List[Tuple[str, bool]]):
        self._set_services([tuple(s) for s in new_services_config])

    def _set_services(self, services: ServicesConfig):
        if self.session.services == services:
            return
        logger.info(f"[GUI] Services changed: {services}")
        self.session.set_services(services)
        self._update_config_values_and_save("services", [list(s) for s in services])
        self._render_service_sections()

    def _update_config_values_and_save(self, key: str, value: Any):
        USER_CONFIG[key] = value
        self.session_config[key] = value 
        if save_user_config():
            logger.info(f"GUI: Saved configuration for key '{key}'.")
        else:
            logger.error(f"GUI: Failed to save configuration change for key '{key}'.")
            # Show a warning to the user
            QMessageBox.warning(self, "Configuration Save Error",
                                f"Failed to save your settings for '{key}'.\n\n"
                                f"Please check file permissions or disk space for the configuration file:\n"
                                f"{USER_CONFIG_FILE}\n\n"
                                "Your changes may not persist after closing the application.")

    def _on_load_images_click(self, cancel_if_ongoing: bool = False):
        # This method is the direct slot for UI signals.
        # It schedules the actual search initiation to run after current event processing.
        QTimer.singleShot(0, lambda: self._execute_search_initiation(cancel_if_ongoing=cancel_if_ongoing))

    def _execute_search_initiation(self, cancel_if_ongoing: bool):
        if self._is_initiating_search:
            logger.debug("[GUI] Search initiation already in progress, ignoring redundant trigger.")
            return

        self._is_initiating_search = True
        try:
            if self.session.is_searching and not cancel_if_ongoing:
                logger.warning("[GUI] Load Images triggered (e.g. button click), but a search is already in progress. Ignoring.")
                return

            artist = self.artist_entry.text().strip()
            album = self.album_entry.text().strip()
            if not album:
                QMessageBox.critical(self, "Input Error", "Album Title is required.")
                return

            logger.info(f"[GUI] Load Images: Artist='{artist}', Album='{album}'")
            try:
                self.session.search(artist, album, self.front_only_var_checkbox.isChecked(), self._batch_size())
            except SessionError as e:
                QMessageBox.critical(self, "Error", f"Could not start search. {e}")
                return
            finally:
                self._update_search_buttons()

            for section in self.service_sections.values():
                section.clear_for_new_search()
            self.notification_manager.clear_all_notifications(immediate=True) # Clear previous notifications
            QMetaObject.invokeMethod(self.image_fetcher, "clear_cache_slot", Qt.QueuedConnection)
        finally:
            self._is_initiating_search = False

    def _batch_size(self) -> Optional[int]:
        batch_size = self.session_config.get("batch_size", DEFAULT_CONFIG.get("batch_size"))
        return int(batch_size) if batch_size is not None else None

    def _on_cancel_search_click(self):
        logger.info("[GUI] Cancel search button clicked.")
        try:
            self.session.cancel()
        except SessionError as e:
            QMessageBox.critical(self, "Worker Communication Error", str(e))
        self._update_search_buttons()
        self._refresh_section_statuses()

    def _request_load_more(self, service_name: str):
        logger.info(f"[GUI] Requesting more images for {service_name}")
        try:
            self.session.load_more(service_name, self._batch_size())
        except SessionError as e:
            QMessageBox.critical(self, "Worker Communication Error", str(e))
        self.service_sections[service_name].refresh_status()

    def _poll_event_queue(self):
        if not self.isVisible(): return
        try:
            for event in self.session.poll():
                logger.info(f"[GUI] Event from worker: {str(event)[:100]}")
                self._show_worker_event(event)
        except Exception as e:
            logger.error(f"[GUI] Error processing worker events: {e}", exc_info=True)

    def _on_image_double_click(self, image_data: Union[PotentialImage, ImageResult], preloaded_bytes_qba: QByteArray):
        if not self.isVisible(): return
        preloaded_bytes = preloaded_bytes_qba.data() if preloaded_bytes_qba else None
        
        full_url = image_data.full_image_url
        logger.info(f"[GUI] Image double-click: Starting save process for {full_url}")

        filename = saving.filename_for(image_data, self.session_config)
        output_dir = saving.output_dir(self.session_config)
        logger.info(f"[GUI] Generated filename: {filename}")

        download_path_str = ""
        if self.session_config.get("no_save_prompt", False):
            try:
                output_dir.mkdir(parents=True, exist_ok=True)
                download_path_str = str(output_dir / filename)
            except OSError as e:
                logger.error(f"[GUI] Error creating output directory {output_dir}: {e}")
                QMessageBox.critical(self, "Save Error", f"Could not create directory:\n{output_dir}\n\n{e}")
                return
            logger.info(f"[GUI] Saving directly to: {download_path_str}")
        else:
            initial_dir = output_dir
            try:
                initial_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                initial_dir = pathlib.Path.home()
                logger.warning(f"[GUI] Could not ensure initial_dir {output_dir}, falling back to {initial_dir}")

            file_ext = pathlib.Path(filename).suffix
            file_types = f"{file_ext.upper()[1:]} Image (*{file_ext});;JPEG Image (*.jpg *.jpeg);;PNG Image (*.png);;All files (*.*)"
            proposed_path = str(initial_dir / filename)

            download_path_str, _ = QFileDialog.getSaveFileName(
                self, "Save Album Art As...", proposed_path, file_types
            )
            if not download_path_str:
                logger.info("[GUI] Save dialog cancelled."); return
        
        download_path = pathlib.Path(download_path_str)
        
        # Use NotificationManager instead of modal dialog
        notification_text = f"Downloading to:\n{download_path.name}"
        # Create a unique ID for this download operation, e.g., based on path or URL
        # Using path as string for the dictionary key later
        download_op_key = str(download_path)
        notification_id = f"{DOWNLOAD_NOTIFICATION_PREFIX}{download_op_key}"

        self.active_download_notifications[download_op_key] = notification_id
        
        self.notification_manager.show_notification(
            text=notification_text,
            timeout_ms=None,  # No timeout
            dismissable_by_user=False, # Not dismissable by click
            can_timeout=False, # No auto-timeout
            notification_id=notification_id
        )
        QApplication.processEvents()


        if preloaded_bytes:
            logger.debug(f"[GUI] Queuing prime_cache_slot for ImageFetcher for {full_url} with preloaded bytes before download.")
            QMetaObject.invokeMethod(
                self.image_fetcher, 
                "prime_cache_slot", 
                Qt.QueuedConnection,
                Q_ARG(str, full_url),
                Q_ARG(QByteArray, preloaded_bytes_qba),
                Q_ARG(bool, True) # overwrite = True
            )
        
        self.download_thread = QThread(self) 
        self.current_download_worker = ImageDownloaderWorker(full_url, download_path, self.image_fetcher)
        self.current_download_worker.moveToThread(self.download_thread)

        self.current_download_worker.download_completed.connect(self._handle_download_completed)
        self.download_thread.started.connect(self.current_download_worker.run)
        
        self.current_download_worker.download_completed.connect(self.download_thread.quit)
        self.current_download_worker.download_completed.connect(self._clear_current_download_worker) 
        self.current_download_worker.download_completed.connect(self.current_download_worker.deleteLater)
        
        self.download_thread.finished.connect(self.download_thread.deleteLater)
        self.download_thread.finished.connect(self._clear_download_thread) 
        
        self.download_thread.start()

    def _show_worker_event(self, event: Any):
        """Updates the UI after the session has applied `event` to its state."""
        section = self.service_sections.get(getattr(event, "service_name", None))

        if isinstance(event, EVT_ServiceError):
            logger.error(f"[GUI] Error from worker service {event.service_name}: {event.message}")
            if event.service_name in ("WorkerInitialization", "WorkerLoop"):
                QMessageBox.critical(self, "Background Service Error", f"A critical error occurred:\n{event.message}")
        elif isinstance(event, EVT_AllSearchesConcluded):
            self._update_search_buttons()
            self._refresh_section_statuses()
        elif section is None:
            self._refresh_section_statuses()
        elif isinstance(event, EVT_PotentialImageFound):
            section.show_image(event.potential_image)
        elif isinstance(event, EVT_ImageResolved):
            section.show_resolved_image(event.image_result)
        elif isinstance(event, (EVT_ServiceBatchSucceeded, EVT_ServiceBatchCancelled, EVT_ServiceBatchErrored)):
            section.show_batch_finished()
        else:
            section.refresh_status()

    def _load_and_display_current_album_art(self, set_min_dimensions: bool = True):
        if not self.current_album_art_path or \
           not self.current_art_image_widget or \
           not self.current_art_dimensions_label or \
           not self.current_art_display_container:
            logger.debug("[GUI] Current album art path or UI elements not available for display.")
            return

        file_path = pathlib.Path(self.current_album_art_path)
        if not file_path.exists() or not file_path.is_file():
            logger.warning(f"[GUI] Current album art file does not exist or is not a file: {file_path}")
            self.current_art_dimensions_label.setText("Art Not Found")
            self.current_art_display_container.setVisible(True) # Show container with error
            return

        pixmap = QPixmap()
        if not pixmap.load(str(file_path)):
            logger.error(f"[GUI] Failed to load current album art from: {file_path}")
            self.current_art_dimensions_label.setText("Load Error")
            self.current_art_display_container.setVisible(True) # Show container with error
            return

        # Scale pixmap to fit display size, maintaining aspect ratio
        scaled_pixmap = pixmap.scaled(self.CURRENT_ART_IMAGE_SIZE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        
        # Create rounded version for display
        rounded_display_pixmap = ImageFrame._create_rounded_pixmap(scaled_pixmap, THUMBNAIL_CORNER_RADIUS)
        
        self.current_art_image_widget.set_display_pixmap(rounded_display_pixmap)
        self.current_art_dimensions_label.setText(f"{pixmap.width()}x{pixmap.height()}")

        # Auto-fill min_dims_entry with the new image's dimensions
        if set_min_dimensions and self.min_dims_entry:
            new_dims_text = f"{pixmap.width()}x{pixmap.height()}"
            if self.min_dims_entry.text() != new_dims_text: # Avoid unnecessary signal emissions if same
                self.min_dims_entry.setText(new_dims_text)
                logger.info(f"[GUI] Auto-filled min dimensions to: {new_dims_text}")
            
        # Signals are now connected in _setup_ui_frames to avoid multiple connections.
        
        self.current_art_display_container.setVisible(True)
        logger.info(f"[GUI] Displayed current album art: {file_path}")

    def _handle_current_art_set_path(self):
        # Allow this function to proceed even if the container is not visible,
        # as it might be called via shortcut when no art is initially loaded or widget was closed.
        # The QFileDialog.getOpenFileName itself doesn't need the widget to be visible.
        # _load_and_display_current_album_art will handle making it visible if a new image is chosen.

        image_file_types = "Image files (*.png *.jpg *.jpeg *.bmp *.gif);;All files (*.*)"
        # Use last known directory or default downloads
        initial_dir_str = str(pathlib.Path(self.current_album_art_path).parent) if self.current_album_art_path and pathlib.Path(self.current_album_art_path).exists() else self.session_config.get("default_output_dir", str(get_user_downloads_folder()))
        
        new_path_str, _ = QFileDialog.getOpenFileName(
            self, "Select Album Art Image", initial_dir_str, image_file_types
        )

        if new_path_str:
            logger.info(f"[GUI] New current album art path selected: {new_path_str}")
            self.current_album_art_path = new_path_str
            self._load_and_display_current_album_art() # This will refresh the display and make it visible
        else:
            logger.info("[GUI] Set current album art path cancelled by user.")
            # If it was hidden and user cancelled, ensure it stays hidden or visible based on if a path is still set
            if not self.current_album_art_path:
                 self.current_art_display_container.setVisible(False)
            else: # Path still exists, ensure it's visible
                 self.current_art_display_container.setVisible(True)


    def _handle_current_art_close_widget(self):
        logger.info("[GUI] Closing current album art display.")
        if self.current_art_display_container:
            self.current_art_display_container.setVisible(False)
        
        self.current_album_art_path = None

        # Reset the displayed image to placeholder and text
        if self.current_art_image_widget:
            raw_placeholder = QPixmap(self.CURRENT_ART_IMAGE_SIZE)
            raw_placeholder.fill(QColor(220, 220, 220))
            rounded_placeholder = ImageFrame._create_rounded_pixmap(raw_placeholder, THUMBNAIL_CORNER_RADIUS)
            self.current_art_image_widget.set_display_pixmap(rounded_placeholder)
        if self.current_art_dimensions_label:
            self.current_art_dimensions_label.setText("No Art Loaded")


    def _handle_current_art_open_image(self):
        if self.current_album_art_path:
            logger.info(f"[GUI] Current art clicked: {self.current_album_art_path}. Opening image file.")
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.current_album_art_path))
        else:
            logger.warning("[GUI] Current art clicked to open image, but path is not set.")

    def _handle_current_art_open_folder(self):
        if self.current_album_art_path:
            parent_dir = str(pathlib.Path(self.current_album_art_path).parent)
            logger.info(f"[GUI] Current art context menu: Opening parent folder: {parent_dir}")
            QDesktopServices.openUrl(QUrl.fromLocalFile(parent_dir))
        else:
            logger.warning("[GUI] Current art context menu to open folder, but path is not set.")

    @Slot(pathlib.Path, bool, str)
    def _handle_download_completed(self, path: pathlib.Path, success: bool, error_msg: str = ""):
        logger.debug(f"[GUI] _handle_download_completed called for path: {path}, success: {success}")
        
        download_op_key = str(path)
        notification_id = self.active_download_notifications.pop(download_op_key, None)

        if not self.isVisible():
            if notification_id: # Still try to dismiss it if window closed mid-download
                self.notification_manager.dismiss_notification(notification_id, immediate=True)
            return

        if success:
            if notification_id:
                final_text = f"Saved to:\n{path.name}"
                self.notification_manager.update_notification(notification_id, final_text)
                # Make it dismissable and timed out
                widget = self.notification_manager._notifications.get(notification_id)
                if widget:
                    widget.set_dismissable_by_user(True)
                    widget.set_can_timeout(True)
                    widget.start_timeout(DEFAULT_TIMEOUT_MS * 2) # Longer timeout for success message
            
            if self.session_config.get("exit_on_download", False):
                logger.info("exit_on_download is True - shutting down application")
                # Allow notification to show briefly if possible
                QTimer.singleShot(1000, self.close)
            
        else: # Download failed
            if notification_id:
                final_text = f"Failed to download:\n{path.name}\nError: {error_msg}"
                self.notification_manager.update_notification(notification_id, final_text)
                # Make it dismissable and timed out with a longer duration for error
                widget = self.notification_manager._notifications.get(notification_id)
                if widget:
                    widget.set_dismissable_by_user(True)
                    widget.set_can_timeout(True)
                    widget.start_timeout(DEFAULT_TIMEOUT_MS * 3) # Even longer for errors
            else: # Should not happen if notification was shown
                QMessageBox.critical(self, "Download Failed", f"Failed to download image.\nError: {error_msg}")


    @Slot()
    def _clear_current_download_worker(self):
        self.current_download_worker = None
        logger.debug("[GUI] Cleared current_download_worker reference.")

    @Slot()
    def _clear_download_thread(self):
        if self.download_thread and not self.download_thread.isRunning(): 
            self.download_thread = None
            logger.debug("[GUI] Cleared download_thread reference.")
        elif self.download_thread:
             logger.debug("[GUI] _clear_download_thread called, but thread might still be marked as running or parented elsewhere.")
