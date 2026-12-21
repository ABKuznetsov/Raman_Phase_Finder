"""Read-only previews of detached Gain, Deconvolution and Quantification results."""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QLabel, QListWidget, QListWidgetItem,
    QPlainTextEdit, QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.plugin_api.analysis import (
    DeconvolutionRequest, DeconvolutionResult, GainRequest, GainResult,
    QuantificationRequest, QuantificationResult,
)
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.data import ReferenceKey

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.analysis_dispatch import AnalysisMethod


_MISSING = "—"
_QUANTITY_LABELS = {
    "score": "Score", "profile_coefficient": "Profile coefficient",
    "fraction": "Fraction", "concentration": "Concentration",
}


def _number(value: float | None) -> str:
    return _MISSING if value is None else format(value, ".10g")


def _unit(label: str, unit: str | None) -> str:
    return f"{label} [{unit}]" if unit else label


def _key(key: ReferenceKey) -> str:
    return f"{key.source_id} / {key.entry_id}"


def _label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName(object_name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(True)
    return label


def _text_panel(object_name: str, text: str = "") -> QPlainTextEdit:
    panel = QPlainTextEdit()
    panel.setObjectName(object_name)
    panel.setReadOnly(True)
    panel.setPlainText(text)
    return panel


def _table(object_name, headers, rows) -> QTableWidget:
    rows = tuple(rows)
    table = QTableWidget(len(rows), len(headers))
    table.setObjectName(object_name)
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(True)
    for row_index, row in enumerate(rows):
        for column_index, text in enumerate(row):
            cell = QTableWidgetItem(text)
            cell.setToolTip(f"<span>{escape(text)}</span>")
            table.setItem(row_index, column_index, cell)
    return table


def _band_values(band):
    return tuple(_number(value) for value in (band.position, band.intensity, band.width, band.uncertainty))


def _band_headers(x_unit, y_unit):
    return (_unit("Position", x_unit), _unit("Intensity", y_unit),
            _unit("FWHM", x_unit), _unit("Position uncertainty", x_unit))


def _metrics(metrics) -> list[str]:
    return [f"{metric.metric}: {_number(metric.value)} {metric.unit}" for metric in metrics]


def _details_page(table, details_for_row, object_name) -> QSplitter:
    details = _text_panel(object_name)
    details.setMinimumHeight(100)
    page = QSplitter(Qt.Orientation.Vertical)
    page.addWidget(table)
    page.addWidget(details)
    page.setStretchFactor(0, 3)
    page.setStretchFactor(1, 2)

    def show_details(row, _column, _previous_row, _previous_column):
        details.setPlainText(details_for_row(row) if row >= 0 else "")

    table.currentCellChanged.connect(show_details)
    if table.rowCount():
        table.setCurrentCell(0, 0)
    return page


class PluginAnalysisResultDialog(QDialog):
    """Display one completed plugin run without editing or applying it."""

    def __init__(
        self,
        result: GainResult | DeconvolutionResult | QuantificationResult,
        request: GainRequest | DeconvolutionRequest | QuantificationRequest,
        method: AnalysisMethod,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("pluginAnalysisResultDialog")
        self.resize(1040, 650)
        layout = QVBoxLayout(self)
        identity = method.method
        provenance = f"{method.label} · {identity.plugin_id} {identity.version} · {identity.contribution_id}"
        method_label = _label(provenance, "pluginAnalysisResultMethod")
        if identity.digest is not None:
            method_label.setToolTip(f"Release SHA-256: {identity.digest}")
        layout.addWidget(method_label)
        layout.addWidget(_label("Read-only preview. No project data was changed."))
        self._tabs = QTabWidget()
        self._tabs.setObjectName("pluginAnalysisResultTabs")
        layout.addWidget(self._tabs, 1)

        if isinstance(result, GainResult) and isinstance(request, GainRequest):
            i18n.caption(self, "Plugin Gain — Preview", "setWindowTitle")
            self._gain(result, request)
        elif isinstance(result, DeconvolutionResult) and isinstance(request, DeconvolutionRequest):
            i18n.caption(self, "Plugin Deconvolution — Preview", "setWindowTitle")
            self._deconvolution(result, request)
        elif isinstance(result, QuantificationResult) and isinstance(request, QuantificationRequest):
            i18n.caption(self, "Plugin Quantification — Preview", "setWindowTitle")
            self._quantification(result, request)
        else:
            raise TypeError("The result does not match the preview request.")

        diagnostics = _text_panel(
            "pluginAnalysisResultDiagnostics", "\n".join(result.diagnostics) or "No diagnostics were reported.",
        )
        self._tabs.addTab(diagnostics, "Diagnostics")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _gain(self, result: GainResult, request: GainRequest) -> None:
        evidence, scale = request.evidence, result.score_scale
        names = {card.key: card.name or card.formula or card.key.entry_id for card in request.references}
        bands = {item.id: item.band for item in result.evidence_bands}

        table = _table(
            "pluginGainCandidates",
            ("Rank", "Candidate", "Reference", _unit(scale.metric, scale.unit), _unit("Shift", evidence.x_unit),
             "Paired", "Masked", "Unexplained"),
            ((str(rank), names.get(row.match.reference, _key(row.match.reference)), _key(row.match.reference),
              _number(row.match.score), _number(row.match.shift), str(len(row.match.pairs)),
              str(len(row.masked_reference_indices)), str(len(row.unexplained_evidence_ids)))
             for rank, row in enumerate(result.candidates, 1)),
        )

        def candidate_details(index):
            row = result.candidates[index]
            match = row.match
            lines = _metrics(match.metrics)
            if match.reference_profile_id is not None:
                lines.append(f"Reference profile: {match.reference_profile_id}")
            for pair in match.pairs:
                measured = _number(bands[pair.evidence_id].position)
                original = match.reference_bands[pair.reference_band_index].position
                lines.append(
                    f"Pair {pair.evidence_id}: measured {measured} ↔ reference {_number(original)}"
                    f" · shifted {_number(original + match.shift)} {evidence.x_unit}",
                )
            if row.masked_reference_indices:
                positions = ", ".join(_number(match.reference_bands[i].position + match.shift)
                                      for i in row.masked_reference_indices)
                lines.append(f"Masked reference positions after shift: {positions} {evidence.x_unit}")
            if row.unexplained_evidence_ids:
                lines.append("Unexplained evidence: " + ", ".join(row.unexplained_evidence_ids))
            return "\n".join(lines) or "No additional evidence or metrics were reported."

        primary = QWidget()
        primary_layout = QVBoxLayout(primary)
        primary_layout.addWidget(_label(
            f"Ranking metric: {_unit(scale.metric, scale.unit)} (higher is better). "
            "Scores are not identification probabilities and do not accept phases."
            + (" No candidates were reported." if not result.candidates else ""),
            "pluginGainScale",
        ))
        primary_layout.addWidget(_details_page(table, candidate_details, "pluginGainCandidateDetails"), 1)
        self._tabs.addTab(primary, "Candidates")

        self._tabs.addTab(_table(
            "pluginGainEvidence",
            ("Evidence ID", *_band_headers(evidence.x_unit, evidence.y_unit),
             _unit("Prominence", evidence.y_unit), "Confidence [1]"),
            ((item.id, *_band_values(item.band), _number(item.prominence), _number(item.confidence))
             for item in result.evidence_bands),
        ), "Evidence bands")

        coverage = QWidget()
        coverage_layout = QVBoxLayout(coverage)
        coverage_layout.addWidget(_label(f"Evaluated: {len(result.evaluated)} · Skipped: {len(result.skipped)}"))
        coverage_layout.addWidget(_table(
            "pluginGainCoverage", ("Candidate", "Reference", "Coverage", "Reason"),
            [(names.get(key, _key(key)), _key(key), "Evaluated", "") for key in result.evaluated]
            + [(names.get(item.reference, _key(item.reference)), _key(item.reference), "Skipped", item.reason)
               for item in result.skipped],
        ), 1)
        self._tabs.addTab(coverage, "Coverage")

    def _deconvolution(self, result: DeconvolutionResult, request: DeconvolutionRequest) -> None:
        observed = request.observed
        names = {phase.reference.key: phase.reference.name or phase.reference.formula or phase.reference.key.entry_id
                 for phase in request.phases}
        curves = _FitCurves(observed)
        curves.add("Observed (dashed)", observed, "#eeeeee", checked=True, dashed=True)
        if result.modeled is not None:
            curves.add("Fitted model (including any fitted background)", result.modeled, "#56b4e9", checked=True)
        curves.add("Residual after requested removals", result.residual, "#e69f00", checked=True)
        if result.background is not None:
            curves.add("Fitted background", result.background, "#cc79a7", checked=False)
        for index, component in enumerate(result.components):
            curves.add(f"Phase profile: {names.get(component.reference, _key(component.reference))}",
                       component.curve, pg.intColor(index, hues=12), checked=False,
                       tooltip=_key(component.reference))
        for index, fitted in enumerate(result.bands):
            if fitted.curve is not None:
                name = "Unassigned" if fitted.reference is None else names.get(fitted.reference, _key(fitted.reference))
                curves.add(f"Band {index + 1}: {_number(fitted.band.position)} {observed.x_unit} · {name}",
                           fitted.curve, pg.intColor(index, hues=12), checked=False)
        self._tabs.addTab(curves, "Curves")

        components = QWidget()
        components_layout = QVBoxLayout(components)
        components_layout.addWidget(_label("Fitted signal coefficients are not phase fractions."))
        components_layout.addWidget(_table(
            "pluginDeconvolutionComponents", ("Phase", "Reference", "Fitted coefficient", "Coefficient unit"),
            ((names.get(component.reference, _key(component.reference)), _key(component.reference),
              _number(component.coefficient), component.coefficient_unit or _MISSING)
             for component in result.components),
        ), 1)
        self._tabs.addTab(components, "Components")

        table = _table(
            "pluginDeconvolutionBands",
            ("Band", "Assignment", *_band_headers(observed.x_unit, observed.y_unit), "Ambiguous", "Subtracted"),
            ((str(index), "Unassigned" if item.reference is None else names.get(item.reference, _key(item.reference)),
              *_band_values(item.band), "Yes" if item.ambiguous else "No", "Yes" if item.subtracted else "No")
             for index, item in enumerate(result.bands, 1)),
        )

        def band_details(index):
            item = result.bands[index]
            lines = [] if item.reference is None else [f"Reference: {_key(item.reference)}"]
            if item.band.mode:
                lines.append(f"Mode: {item.band.mode}")
            if item.band.vibration:
                lines.append(f"Vibration: {item.band.vibration}")
            lines.extend(_metrics(item.fit_metrics))
            return "\n".join(lines) or "No additional fit metrics were reported for this band."

        self._tabs.addTab(_details_page(table, band_details, "pluginDeconvolutionBandDetails"), "Fitted bands")

    def _quantification(self, result: QuantificationResult, request: QuantificationRequest) -> None:
        scale = result.scale
        quantity = _QUANTITY_LABELS.get(scale.quantity, scale.quantity)
        estimates = {item.reference: item for item in result.estimates}
        rows = []
        for phase in request.phases:
            card = phase.reference
            estimate = estimates.get(card.key)
            rows.append((
                card.name or card.formula or card.key.entry_id, _key(card.key),
                _number(estimate.value) if estimate is not None else "Not reported",
                _number(estimate.standard_uncertainty) if estimate is not None else _MISSING,
            ))
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(_label(
            f"Quantity: {_unit(quantity, scale.unit)}\nBasis: {scale.basis}", "pluginQuantificationScale",
        ))
        if scale.quantity in {"score", "profile_coefficient"}:
            layout.addWidget(_label("These values are not phase fractions or concentrations."))
        layout.addWidget(_table(
            "pluginQuantificationEstimates",
            ("Phase", "Reference", _unit(quantity, scale.unit), _unit("Standard uncertainty", scale.unit)),
            rows,
        ), 1)
        self._tabs.addTab(page, "Estimates")


class _FitCurves(QSplitter):
    """Controls only visibility; curves remain on the provider's original grid."""

    def __init__(self, observed: SpectrumView) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self._list = QListWidget()
        self._list.setObjectName("pluginDeconvolutionCurves")
        self._list.setAccessibleName("Toggle fitted curves")
        self._list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._plot = pg.PlotWidget()
        self._plot.setObjectName("pluginDeconvolutionPlot")
        self._plot.setMenuEnabled(False)
        i18n.caption(self._plot, "Plugin deconvolution", "setTitle")
        # AxisItem labels are rendered as HTML; provider-supplied units are text.
        self._plot.setLabel("bottom", escape(_unit("Coordinate", observed.x_unit)))
        self._plot.setLabel("left", escape(_unit("Signal", observed.y_unit)))
        self._curves: list[tuple[SpectrumView, QPen]] = []
        self._visible: dict[int, pg.PlotDataItem] = {}
        self.addWidget(self._list)
        self.addWidget(self._plot)
        self.setStretchFactor(1, 1)
        self.setSizes([320, 680])
        self._list.itemChanged.connect(self._visibility_changed)

    def add(self, label, view, color, *, checked, dashed=False, tooltip=None) -> None:
        color = QColor(color)
        style = Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine
        index = len(self._curves)
        self._curves.append((view, pg.mkPen(color, width=2, style=style)))
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, index)
        item.setData(Qt.ItemDataRole.DecorationRole, color)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        description = f"{label} · {tooltip}" if tooltip else label
        item.setToolTip(f"<span>{escape(description)}</span>")
        self._list.addItem(item)
        self._visibility_changed(item)

    def _visibility_changed(self, item: QListWidgetItem) -> None:
        index = item.data(Qt.ItemDataRole.UserRole)
        current = self._visible.get(index)
        if item.checkState() == Qt.CheckState.Checked and current is None:
            spectrum, pen = self._curves[index]
            line = self._plot.plot(spectrum.x, spectrum.y, pen=pen)
            if pen.style() == Qt.PenStyle.DashLine:
                # Keep the observation visible even when the fitted model overlaps it.
                line.setZValue(1)
            self._visible[index] = line
        elif item.checkState() != Qt.CheckState.Checked and current is not None:
            self._plot.removeItem(self._visible.pop(index))
