"""Tk view of the common publication settings."""

import tkinter as tk
from tkinter import simpledialog, ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plot_export.options import (
    CANVAS_DPI, DPI_RANGE, FORMAT_HINTS, FORMAT_LABELS, QUALITY_RANGE, RASTER, TEXT_MODE_LABELS, WIDTH_RANGE_MM,
    PlotExportFormat, PlotExportOptions, SvgTextMode,
)


class PlotExportDialog(simpledialog.Dialog):
    def __init__(self, parent, figure, initial):
        self.figure = figure
        self.initial = initial or PlotExportOptions.for_canvas(PlotExportFormat.SVG,
                                                               canvas_width_px=figure.width,
                                                               canvas_height_px=figure.height)
        super().__init__(parent, tr("Publication figure export"))

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(5, 0, 5, 5))
        ttk.Button(buttons, text=tr("Save"), command=self.ok).pack(side="right", padx=4)
        ttk.Button(buttons, text=tr("Cancel"), command=self.cancel).pack(side="right")
        buttons.pack(fill="x")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def body(self, parent):
        parent.columnconfigure(1, weight=1)
        self.format = ttk.Combobox(parent, state="readonly", values=tuple(map(tr, FORMAT_LABELS.values())), width=32)
        self.format.current(tuple(FORMAT_LABELS).index(self.initial.format))
        self._row(parent, "Format", self.format, 0)
        self.width = tk.StringVar(parent, f"{min(max(self.initial.width_mm, WIDTH_RANGE_MM[0]), WIDTH_RANGE_MM[1]):.2f}")
        width = ttk.Spinbox(parent, textvariable=self.width, from_=WIDTH_RANGE_MM[0], to=WIDTH_RANGE_MM[1], increment=.1)
        self._row(parent, "Width", width, 1, unit="mm")
        self.height = ttk.Label(parent)
        self._row(parent, "Height (locked)", self.height, 2)
        size = ttk.Button(parent, text=tr("1:1 canvas size (96 ppi)"), command=self._actual_size)
        size.grid(row=3, column=1, sticky="w", pady=3)
        self.output = ttk.Label(parent)
        self._row(parent, "Output", self.output, 4)
        self.dpi = tk.StringVar(parent, str(self.initial.dpi))
        dpi = ttk.Spinbox(parent, textvariable=self.dpi, from_=DPI_RANGE[0], to=DPI_RANGE[1])
        self.dpi_widgets = self._row(parent, "Raster resolution", dpi, 5, unit="dpi")
        self.quality = tk.StringVar(parent, str(self.initial.jpeg_quality))
        quality = ttk.Spinbox(parent, textvariable=self.quality, from_=QUALITY_RANGE[0], to=QUALITY_RANGE[1])
        self.quality_widgets = self._row(parent, "JPG quality", quality, 6, unit="%")
        self.text_mode = ttk.Combobox(parent, state="readonly", values=tuple(map(tr, TEXT_MODE_LABELS.values())))
        self.text_mode.current(tuple(TEXT_MODE_LABELS).index(self.initial.svg_text_mode))
        self.text_widgets = self._row(parent, "SVG text", self.text_mode, 7)
        self.hint = ttk.Label(parent, wraplength=415, justify="left")
        self.hint.grid(row=8, column=0, columnspan=3, sticky="ew", pady=4)
        self.error = ttk.Label(parent, wraplength=415, justify="left")
        self.error.grid(row=9, column=0, columnspan=3, sticky="ew")
        self.format.bind("<<ComboboxSelected>>", self._update)
        for variable in (self.width, self.dpi, self.quality):
            variable.trace_add("write", self._update)
        self._update()
        return self.format

    @staticmethod
    def _row(parent, label, control, row, unit=""):
        title = ttk.Label(parent, text=tr(label))
        title.grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
        control.grid(row=row, column=1, sticky="ew", pady=3)
        if unit:
            suffix = ttk.Label(parent, text=unit)
            suffix.grid(row=row, column=2, padx=(3, 0))
            return title, control, suffix
        return title, control

    def _actual_size(self):
        width = min(WIDTH_RANGE_MM[1], max(WIDTH_RANGE_MM[0], self.figure.width / CANVAS_DPI * 25.4))
        self.width.set(f"{width:.2f}")

    def _selected_format(self):
        return tuple(FORMAT_LABELS)[self.format.current()]

    def export_options(self):
        try:
            width = float(self.width.get().replace(",", "."))
        except ValueError:
            width = 0.
        if not WIDTH_RANGE_MM[0] <= width <= WIDTH_RANGE_MM[1]:
            raise ValueError("Enter a width between 1 and 2000 mm.")
        format = self._selected_format()
        return PlotExportOptions.for_canvas(
            format, canvas_width_px=self.figure.width, canvas_height_px=self.figure.height,
            width_mm=width,
            dpi=self._integer_option(self.dpi, DPI_RANGE, self.initial.dpi, visible=format in RASTER,
                                     message="Enter a resolution between 72 and 2400 dpi."),
            jpeg_quality=self._integer_option(self.quality, QUALITY_RANGE, self.initial.jpeg_quality,
                                              visible=format is PlotExportFormat.JPG,
                                              message="Enter a JPG quality between 1 and 100."),
            svg_text_mode=tuple(TEXT_MODE_LABELS)[self.text_mode.current()],
        )

    @staticmethod
    def _integer_option(variable, bounds, fallback, *, visible, message):
        try:
            value = int(variable.get())
        except ValueError:
            value = None
        if value is not None and bounds[0] <= value <= bounds[1]:
            return value
        if visible:
            raise ValueError(message)
        return fallback

    def _update(self, *_):
        format = self._selected_format()
        for controls, visible in ((self.dpi_widgets, format in RASTER),
                                  (self.quality_widgets, format is PlotExportFormat.JPG),
                                  (self.text_widgets, format is PlotExportFormat.SVG)):
            for widget in controls:
                (widget.grid if visible else widget.grid_remove)()
        self.hint.configure(text=tr(FORMAT_HINTS[format]))
        self.error.configure(text="")
        try:
            options = self.export_options()
        except ValueError:
            self.height.configure(text="—")
            self.output.configure(text="—")
            return
        width, height = options.pixel_size()
        self.height.configure(text=f"{options.height_mm:.2f} mm")
        self.output.configure(text=tr("{width} × {height} px at {dpi} dpi").format(
            width=width, height=height, dpi=options.dpi,
        ))

    def validate(self):
        try:
            self.result = self.export_options()
        except ValueError as exc:
            self.error.configure(text=tr(str(exc)))
            return False
        return True
