"""Scale native interface chrome without changing spectroscopy plot geometry."""
from __future__ import annotations

import re

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QAbstractButton, QAbstractItemView, QLayout, QToolButton, QWidget

from vibrational_finder.apps.interface_settings import Scale


_PIXEL = re.compile(r"(?<![\w.])([0-9]+(?:\.[0-9]+)?)px")


def scaled_style(style: str, factor: float) -> str:
    return _PIXEL.sub(
        lambda match: f"{max(1, round(float(match.group(1)) * factor)) if float(match.group(1)) else 0}px",
        style,
    )


def independent_ui_scale(widget: QWidget | None) -> bool:
    while widget is not None:
        if widget.property("independentUiScale"):
            return True
        widget = widget.parentWidget()
    return False


class UiDensity:
    def __init__(self) -> None:
        self._styles: dict[QWidget, tuple[str, str]] = {}
        self._metrics: dict[QWidget, tuple[QSize, QSize]] = {}
        self._layouts: dict[QLayout, tuple[tuple[int, int, int, int], int]] = {}
        self._tables: dict[QAbstractItemView, int] = {}

    def apply(self, root: QWidget, factor: float, scale: Scale = Scale()) -> None:
        plot = getattr(root, "spectrum_plot", None)
        button = factor * scale.buttons / 100
        table = factor * scale.tables / 100
        text = factor * scale.text / 100
        excluded = {
            getattr(root, name, None)
            for name in ("spectrum_plot", "plot_host", "center", "center_splitter", "candidate_panel", "main_splitter")
        }
        for widget in [root, *root.findChildren(QWidget)]:
            if independent_ui_scale(widget):
                continue
            if plot is not None and (widget is plot or plot.isAncestorOf(widget)):
                continue
            toolbar = widget.objectName() == "finderTopToolBar"
            control = toolbar or isinstance(widget, QAbstractButton)
            metric = max(button, .8 * text) if control else factor
            style = widget.styleSheet()
            if style:
                cached = self._styles.get(widget)
                base = style if cached is None or style != cached[1] else cached[0]
                scaled = scaled_style(base, button if toolbar else factor)
                if widget is root:
                    if scale.text != 100:
                        scaled += ("\nQLabel, QMenuBar, QMenu, QLineEdit, QComboBox, QTabBar, QAbstractButton,"
                                   " QGroupBox, QAbstractSpinBox, QStatusBar, QTextEdit, QPlainTextEdit"
                                   f" {{ font-size: {max(8, round(13 * text))}px; }}")
                    if scale.buttons != 100:
                        scaled += (f"\nQPushButton {{ padding: {round(6 * button)}px {round(10 * button)}px; }}")
                    if scale.tables != 100:
                        scaled += (f"\nQTableView, QTreeView, QHeaderView, QHeaderView::section"
                                   f" {{ font-size: {max(8, round(13 * table))}px; }}")
                if scaled != style:
                    widget.setStyleSheet(scaled)
                self._styles[widget] = (base, scaled)
            if widget is not root and widget not in excluded:
                if widget not in self._metrics:
                    self._metrics[widget] = (widget.minimumSize(), widget.maximumSize())
                minimum, maximum = self._metrics[widget]
                widget.setMinimumSize(round(minimum.width() * metric), round(minimum.height() * metric))
                widget.setMaximumSize(
                    *(round(value * metric) if value < 16777215 else value for value in (maximum.width(), maximum.height()))
                )
                if isinstance(widget, QToolButton):
                    size = max(8, round(20 * button))
                    widget.setIconSize(QSize(size, size))
            layout = widget.layout()
            if layout is not None and widget not in excluded:
                if layout not in self._layouts:
                    margins = layout.contentsMargins()
                    self._layouts[layout] = (
                        (margins.left(), margins.top(), margins.right(), margins.bottom()),
                        layout.spacing(),
                    )
                margins, spacing = self._layouts[layout]
                layout.setContentsMargins(*(round(value * factor) for value in margins))
                if spacing >= 0:
                    layout.setSpacing(max(0, round(spacing * factor)))
            if isinstance(widget, QAbstractItemView) and hasattr(widget, "verticalHeader"):
                if widget not in self._tables:
                    self._tables[widget] = widget.verticalHeader().defaultSectionSize()
                widget.verticalHeader().setDefaultSectionSize(max(10, round(self._tables[widget] * table)))
                widget.horizontalHeader().setMinimumSectionSize(max(6, round(20 * factor)))
