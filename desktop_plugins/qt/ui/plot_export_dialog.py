from __future__ import annotations

from PySide6.QtCore import QSize
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.plot_export.options import (
    CANVAS_DPI, DPI_RANGE, FORMAT_HINTS, FORMAT_LABELS, QUALITY_RANGE, RASTER, TEXT_MODE_LABELS, WIDTH_RANGE_MM,
    PlotExportFormat, PlotExportOptions, SvgTextMode,
)


class PlotExportDialog(QDialog):
    def __init__(
        self,
        canvas_size_px: QSize,
        initial_options: PlotExportOptions | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if canvas_size_px.width() <= 0 or canvas_size_px.height() <= 0:
            raise ValueError("canvas_size_px must be positive")
        self.canvas_size_px = QSize(canvas_size_px)
        i18n.caption(self, "Publication figure export", "setWindowTitle")
        self.setMinimumWidth(430)

        default_options = initial_options or PlotExportOptions.for_canvas(
            PlotExportFormat.SVG,
            canvas_width_px=self.canvas_size_px.width(),
            canvas_height_px=self.canvas_size_px.height(),
        )

        self.format_combo = QComboBox()
        for format, label in FORMAT_LABELS.items():
            i18n.choice(self.format_combo, label, format)

        self.format_hint = QLabel()
        self.format_hint.setWordWrap(True)

        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(*WIDTH_RANGE_MM)
        self.width_spin.setDecimals(2)
        self.width_spin.setSuffix(" mm")
        self.width_spin.setValue(default_options.width_mm)

        self.height_label = QLabel()

        self.one_to_one_button = i18n.caption(QPushButton(), "1:1 canvas size (96 ppi)")
        self.pixel_size_label = QLabel()

        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(*DPI_RANGE)
        self.dpi_spin.setValue(default_options.dpi)
        self.dpi_spin.setSuffix(" dpi")
        self.dpi_controls = self._control_row("Raster resolution", self.dpi_spin)

        self.jpeg_quality_spin = QSpinBox()
        self.jpeg_quality_spin.setRange(*QUALITY_RANGE)
        self.jpeg_quality_spin.setValue(default_options.jpeg_quality)
        self.jpeg_quality_spin.setSuffix(" %")
        self.jpeg_controls = self._control_row("JPG quality", self.jpeg_quality_spin)

        self.svg_text_mode_combo = QComboBox()
        for mode, label in TEXT_MODE_LABELS.items():
            i18n.choice(self.svg_text_mode_combo, label, mode)
        text_index = self.svg_text_mode_combo.findData(default_options.svg_text_mode)
        self.svg_text_mode_combo.setCurrentIndex(max(0, text_index))
        self.svg_text_controls = self._control_row("SVG text", self.svg_text_mode_combo)

        form = QFormLayout()
        form.addRow(i18n.label("Format"), self.format_combo)
        form.addRow(i18n.label("Width"), self.width_spin)
        form.addRow(i18n.label("Height (locked)"), self.height_label)
        form.addRow("", self.one_to_one_button)
        form.addRow(i18n.label("Output"), self.pixel_size_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        i18n.standard_buttons(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.dpi_controls)
        layout.addWidget(self.jpeg_controls)
        layout.addWidget(self.svg_text_controls)
        layout.addWidget(self.format_hint)
        layout.addWidget(buttons)

        format_index = self.format_combo.findData(default_options.format)
        self.format_combo.setCurrentIndex(max(0, format_index))
        self.format_combo.currentIndexChanged.connect(self._update_controls)
        self.width_spin.valueChanged.connect(self._update_output_size)
        self.dpi_spin.valueChanged.connect(self._update_output_size)
        self.one_to_one_button.clicked.connect(self._restore_canvas_physical_size)
        i18n.watch(self, "format", lambda dialog: dialog._update_controls())

    @staticmethod
    def _control_row(label: str, control: QWidget) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(i18n.label(label))
        layout.addStretch(1)
        layout.addWidget(control)
        return row

    def _selected_format(self) -> PlotExportFormat:
        return PlotExportFormat(self.format_combo.currentData())

    def _update_output_size(self) -> None:
        options = self.options()
        self.height_label.setText(f"{options.height_mm:.2f} mm")
        width, height = options.pixel_size()
        self.pixel_size_label.setText(i18n.tr("{width} × {height} px at {dpi} dpi").format(
            width=width, height=height, dpi=options.dpi
        ))

    def _update_controls(self) -> None:
        format = self._selected_format()
        self.dpi_controls.setVisible(format in RASTER)
        self.jpeg_controls.setVisible(format is PlotExportFormat.JPG)
        self.svg_text_controls.setVisible(format is PlotExportFormat.SVG)
        self.format_hint.setText(i18n.tr(FORMAT_HINTS[format]))
        self._update_output_size()

    def _restore_canvas_physical_size(self) -> None:
        self.width_spin.setValue(self.canvas_size_px.width() / CANVAS_DPI * 25.4)

    def options(self) -> PlotExportOptions:
        return PlotExportOptions.for_canvas(
            self._selected_format(),
            canvas_width_px=self.canvas_size_px.width(),
            canvas_height_px=self.canvas_size_px.height(),
            width_mm=self.width_spin.value(),
            dpi=self.dpi_spin.value(),
            jpeg_quality=self.jpeg_quality_spin.value(),
            svg_text_mode=SvgTextMode(self.svg_text_mode_combo.currentData()),
        )
