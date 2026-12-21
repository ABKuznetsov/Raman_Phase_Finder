"""Optional Raman search settings, anchored to the Identify split button."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSettings, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from vibrational_finder.ui import language as i18n
from vibrational_finder.plugins.match_ranker import local_match_rankers
from vibrational_finder.plugins.permissions import ReleaseIdentity
from vibrational_finder.raman_gain import RamanPeakPriority


_SETTING = "auto_search/raman_peak_priority"
_MATCH_RANKER_SETTING = "auto_search/match_ranker"
_MATCH_BAND_SOURCE_SETTING = "auto_search/match_band_source"
MATCH_BAND_SOURCE_LABELS = {
    "automatic": "Automatic band detection",
    "confirmed": "Confirmed bands",
}
PEAK_PRIORITY_LABELS = {
    RamanPeakPriority.OFF: "Off",
    RamanPeakPriority.POSITION: "Peak positions",
    RamanPeakPriority.INTENSITY: "Measured intensity",
}


class AutoSearchSetup(QFrame):
    matchRankerChanged = Signal()

    def __init__(self, settings: QSettings, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self._settings = settings
        self.setObjectName("autoSearchSetup")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(330)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 12)
        header = QHBoxLayout()
        title = i18n.label("Identify compounds")
        title.setProperty("uiRole", "sectionTitle")
        header.addWidget(title, 1)
        self.close_button = QToolButton()
        self.close_button.setText("×")
        i18n.caption(self.close_button, "Close search settings", "setAccessibleName")
        self.close_button.clicked.connect(self.hide)
        header.addWidget(self.close_button)
        layout.addLayout(header)

        inventory = QHBoxLayout()
        cards = i18n.label("Local cards available")
        inventory.addWidget(cards, 1)
        self.card_count = QLabel("—")
        self.card_count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        info = ("Cards from enabled local libraries for the current method, before search filters. "
                "Different reference cards for the same phase are counted separately.")
        i18n.caption(cards, info, "setToolTip")
        i18n.caption(self.card_count, info, "setToolTip")
        inventory.addWidget(self.card_count)
        layout.addLayout(inventory)

        band_source_title = i18n.label("Bands used for Match")
        band_source_title.setProperty("uiRole", "sectionTitle")
        layout.addWidget(band_source_title)
        self.band_source_combo = QComboBox()
        self.band_source_combo.setObjectName("matchBandSource")
        i18n.caption(self.band_source_combo, "Bands used for Match", "setAccessibleName")
        i18n.caption(self.band_source_combo,
            "Initial Match only. Confirmed bands are those added manually or saved with Apply detected "
            "in Band search. Gain still uses stable unexplained bands.", "setToolTip"
        )
        for source, label in MATCH_BAND_SOURCE_LABELS.items():
            i18n.choice(self.band_source_combo, label, source)
        source_index = self.band_source_combo.findData(settings.value(_MATCH_BAND_SOURCE_SETTING, "automatic", type=str))
        self.band_source_combo.setCurrentIndex(max(source_index, 0))
        self.band_source_combo.currentIndexChanged.connect(
            lambda _index: settings.setValue(_MATCH_BAND_SOURCE_SETTING, self.band_source_combo.currentData())
        )
        layout.addWidget(self.band_source_combo)

        title = i18n.label("Additional Raman search pass")
        title.setProperty("uiRole", "sectionTitle")
        layout.addWidget(title)
        self.priority_combo = QComboBox()
        i18n.caption(self.priority_combo, "Raman peak priority", "setAccessibleName")
        for priority, label in PEAK_PRIORITY_LABELS.items():
            i18n.choice(self.priority_combo, label, priority.value)
        index = self.priority_combo.findData(settings.value(_SETTING, RamanPeakPriority.OFF.value, type=str))
        self.priority_combo.setCurrentIndex(max(index, 0))
        self.priority_combo.currentIndexChanged.connect(
            lambda _index: settings.setValue(_SETTING, self.peak_priority.value)
        )
        layout.addWidget(self.priority_combo)
        note = i18n.label(
            "An extra pass favors isolated bands by position or by their prominence above the measured background. "
            "Reference intensities are not used. Click Identify compounds to run."
        )
        note.setMaximumWidth(360)
        note.setWordWrap(True)
        note.setProperty("uiRole", "muted")
        layout.addWidget(note)

        ranking_title = i18n.label("Primary Match ranking")
        ranking_title.setProperty("uiRole", "sectionTitle")
        layout.addWidget(ranking_title)
        self.match_ranker_combo = QComboBox()
        i18n.caption(self.match_ranker_combo, "Primary Match ranking", "setAccessibleName")
        i18n.caption(self.match_ranker_combo,
            "Optional authorized plugin for ordering shortlisted candidates. Does not change Gain.", "setToolTip"
        )
        layout.addWidget(self.match_ranker_combo)
        self.match_ranker_combo.currentIndexChanged.connect(self._match_ranker_selected)
        self.refresh_match_rankers()

    @property
    def use_confirmed_bands(self) -> bool:
        return self.band_source_combo.currentData() == "confirmed"

    @property
    def match_ranker(self) -> ReleaseIdentity | None:
        key = self._settings.value(_MATCH_RANKER_SETTING, "", type=str)
        try:
            return ReleaseIdentity(*key.split(":")) if key else None
        except (TypeError, ValueError):
            return None

    def _match_ranker_selected(self, _index: int) -> None:
        self._settings.setValue(_MATCH_RANKER_SETTING, self.match_ranker_combo.currentData() or "")
        self.matchRankerChanged.emit()

    def refresh_match_rankers(self) -> None:
        selected = self.match_ranker
        try:
            available = local_match_rankers().available()
        except (OSError, ValueError, RecursionError):
            available = ()
        with QSignalBlocker(self.match_ranker_combo):
            self.match_ranker_combo.clear()
            i18n.choice(self.match_ranker_combo, "Standard Match", "")
            for manifest in available:
                self.match_ranker_combo.addItem(f"{manifest.name} {manifest.version}", manifest.identity.key)
            if selected is not None:
                index = self.match_ranker_combo.findData(selected.key)
                if index < 0:
                    self.match_ranker_combo.addItem(f"Unavailable: {selected.plugin_id} {selected.version}", selected.key)
                    index = self.match_ranker_combo.count() - 1
                self.match_ranker_combo.setCurrentIndex(index)

    @property
    def peak_priority(self) -> RamanPeakPriority:
        return RamanPeakPriority(self.priority_combo.currentData())

    def show_below(self, anchor: QWidget, cards: int | None) -> None:
        i18n.value_label(self.card_count, f"{cards:,}" if cards is not None else "", "Unavailable")
        self.refresh_match_rankers()
        self.adjustSize()
        screen = anchor.screen().availableGeometry()
        point = anchor.mapToGlobal(QPoint(0, anchor.height() + 4))
        self.move(max(screen.left(), min(point.x(), screen.right() - self.width() + 1)),
                  max(screen.top(), min(point.y(), screen.bottom() - self.height() + 1)))
        self.show()
        self.band_source_combo.setFocus(Qt.FocusReason.PopupFocusReason)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)
