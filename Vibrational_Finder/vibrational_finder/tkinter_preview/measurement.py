"""Native Tk editor for the shared measurement fields."""

import tkinter as tk
from tkinter import simpledialog, ttk

from vibrational_finder.interface_model.language import tr
from .language import caption


class MeasurementDialog(simpledialog.Dialog):
    def __init__(self, parent, measurement):
        self.measurement = measurement
        self.result = None
        super().__init__(parent, tr("Edit measurement"))

    def body(self, frame):
        ttk.Label(frame, text=self.measurement.name).grid(row=0, columnspan=2, sticky="w", pady=(0, 8))
        frame.columnconfigure(1, weight=1)
        self.editors = {}
        for row, field in enumerate(self.measurement.fields, 1):
            caption(ttk.Label(frame), field.label).grid(row=row, sticky="nw", padx=(0, 8), pady=4)
            if field.multiline:
                widget = tk.Text(frame, width=40, height=4, wrap="word")
                widget.insert("1.0", field.value)
                read = lambda entry=widget: entry.get("1.0", "end-1c")
            else:
                widget = ttk.Entry(frame, width=40)
                widget.insert(0, field.value)
                read = widget.get
            widget.grid(row=row, column=1, sticky="ew", pady=4)
            self.editors[field.key] = read
        return frame

    def apply(self):
        self.result = {field.key: self.editors[field.key]().strip() for field in self.measurement.fields}
