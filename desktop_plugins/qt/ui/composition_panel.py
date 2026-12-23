from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QVBoxLayout, QWidget

from vibrational_finder.ui.language import caption, choice
from vibrational_finder.interface_model.reference_browsing import ENABLED_REFERENCE_SOURCES, ENABLED_REFERENCE_SOURCES_LABEL
from vibrational_finder.interface_model.panels import (
    CLEAR_SEARCH_LABEL, COMPOSITION_SEARCH_LABELS, ELEMENT_FILTERS_LABEL, SEARCH_QUERY_PLACEHOLDER,
)
from vibrational_finder.ui.element_filter import PeriodicTableWidget


class SpectroscopyCompositionPanel(QWidget):
    """XRD-shaped chemistry/search panel with spectroscopy result content."""

    requiredElementToggled = Signal(str)
    excludedElementToggled = Signal(str)
    elementsPainted = Signal(list, str)
    exclusionModeToggleRequested = Signal()
    searchRequested = Signal(str)
    resetRequested = Signal()

    def __init__(self, accepted_results: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("spectroscopyCompositionPanel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setObjectName("compositionSplitter")
        outer.addWidget(self.splitter)

        element_panel = QWidget()
        element_panel.setObjectName("compositionElements")
        element_layout = QVBoxLayout(element_panel)
        element_layout.setContentsMargins(5, 4, 5, 4)
        element_layout.setSpacing(3)
        title = caption(QLabel(), ELEMENT_FILTERS_LABEL)
        title.setProperty("uiRole", "sectionTitle")
        element_layout.addWidget(title)
        self.element_table = PeriodicTableWidget()
        self.element_table.setObjectName("periodicTable")
        self.element_table.leftClicked.connect(self.requiredElementToggled)
        self.element_table.rightClicked.connect(self.excludedElementToggled)
        self.element_table.elementsPainted.connect(self.elementsPainted)
        self.element_table.modeToggleRequested.connect(self.exclusionModeToggleRequested)
        element_layout.addWidget(self.element_table, 1)
        self.splitter.addWidget(element_panel)

        controls_panel = QWidget()
        controls_panel.setObjectName("compositionControls")
        controls_layout = QVBoxLayout(controls_panel)
        controls_layout.setContentsMargins(6, 4, 6, 4)
        controls_layout.setSpacing(5)
        self.filter_summary = QLabel("Chemical filter: none")
        self.filter_summary.setObjectName("compositionFilterSummary")
        self.filter_summary.setWordWrap(True)
        controls_layout.addWidget(self.filter_summary)
        self.query_edit = QLineEdit()
        self.query_edit.setObjectName("compositionQueryEdit")
        caption(self.query_edit, SEARCH_QUERY_PLACEHOLDER, "setPlaceholderText")
        controls_layout.addWidget(self.query_edit)
        self.reference_source = QComboBox()
        self.reference_source.setObjectName("referenceSearchSource")
        controls_layout.addWidget(self.reference_source)
        self.set_reference_sources(())
        actions = QHBoxLayout()
        self.search_button = caption(QPushButton(), COMPOSITION_SEARCH_LABELS["search"])
        self.search_button.setObjectName("compositionSearchButton")
        self.reset_button = caption(QPushButton(), CLEAR_SEARCH_LABEL)
        self.reset_button.setObjectName("compositionResetButton")
        actions.addWidget(self.search_button)
        actions.addWidget(self.reset_button)
        controls_layout.addLayout(actions)
        controls_layout.addWidget(accepted_results, 1)
        self.splitter.addWidget(controls_panel)

        self.search_button.clicked.connect(lambda: self.searchRequested.emit(self.query_edit.text().strip()))
        self.query_edit.returnPressed.connect(lambda: self.searchRequested.emit(self.query_edit.text().strip()))
        self.reset_button.clicked.connect(self.resetRequested)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([260, 390])

    def set_search_mode(self, mode: str) -> None:
        if mode not in COMPOSITION_SEARCH_LABELS:
            raise ValueError(f"Unknown search mode: {mode}")
        caption(self.search_button, COMPOSITION_SEARCH_LABELS[mode])
        self.search_button.setProperty("searchMode", mode)
        self.search_button.style().unpolish(self.search_button)
        self.search_button.style().polish(self.search_button)
        self.search_button.update()
        self.reference_source.setVisible(mode == "search")

    def set_reference_sources(self, sources) -> None:
        selected = self.reference_source.currentData()
        self.reference_source.blockSignals(True)
        try:
            self.reference_source.clear()
            choice(self.reference_source, ENABLED_REFERENCE_SOURCES_LABEL, ENABLED_REFERENCE_SOURCES)
            for source in sources:
                choice(self.reference_source, source.name, source.id)
            self.reference_source.setCurrentIndex(max(0, self.reference_source.findData(selected)))
        finally:
            self.reference_source.blockSignals(False)
