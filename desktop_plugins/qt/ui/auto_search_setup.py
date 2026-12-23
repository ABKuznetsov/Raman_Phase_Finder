"""Optional Raman search settings, anchored to the Identify split button."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from vibrational_finder.ui import language as i18n
from vibrational_finder.interface_model.phase_search import MATCH_BAND_SOURCE_LABELS, PEAK_PRIORITY_LABELS, ranker_choices


class AutoSearchSetup(QFrame):
    matchRankerChanged = Signal()

    def __init__(self, read_options, store_options, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self._read_options = read_options
        self._store_options = store_options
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
        self.band_source_combo.currentIndexChanged.connect(self._options_selected)
        layout.addWidget(self.band_source_combo)

        title = i18n.label("Additional Raman search pass")
        title.setProperty("uiRole", "sectionTitle")
        layout.addWidget(title)
        self.priority_combo = QComboBox()
        i18n.caption(self.priority_combo, "Raman peak priority", "setAccessibleName")
        for priority, label in PEAK_PRIORITY_LABELS.items():
            i18n.choice(self.priority_combo, label, priority)
        self.priority_combo.currentIndexChanged.connect(self._options_selected)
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
        self.match_ranker_combo.currentIndexChanged.connect(self._options_selected)
        self.refresh_match_rankers()

    def _options_selected(self, _index: int) -> None:
        self._store_options({
            "band_source": self.band_source_combo.currentData(),
            "peak_priority": self.priority_combo.currentData(),
            "match_ranker": self.match_ranker_combo.currentData() or "",
        })
        self.matchRankerChanged.emit()

    def refresh_match_rankers(self) -> None:
        options = self._read_options()
        with QSignalBlocker(self.band_source_combo), QSignalBlocker(self.priority_combo), QSignalBlocker(self.match_ranker_combo):
            self.band_source_combo.setCurrentIndex(self.band_source_combo.findData(options.band_source))
            self.priority_combo.setCurrentIndex(self.priority_combo.findData(options.peak_priority))
            self.match_ranker_combo.clear()
            i18n.choice(self.match_ranker_combo, "Standard Match", "")
            for key, label in ranker_choices():
                self.match_ranker_combo.addItem(label, key)
            if options.match_ranker:
                index = self.match_ranker_combo.findData(options.match_ranker)
                if index < 0:
                    plugin, version, _ = options.match_ranker.split(":")
                    self.match_ranker_combo.addItem(f"{i18n.tr('Unavailable')}: {plugin} {version}", options.match_ranker)
                    index = self.match_ranker_combo.count() - 1
                self.match_ranker_combo.setCurrentIndex(index)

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
