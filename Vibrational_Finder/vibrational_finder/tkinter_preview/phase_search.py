"""Tk controls for the project's Match and Gain options."""

from tkinter import simpledialog, ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.phase_search import MATCH_BAND_SOURCE_LABELS, PEAK_PRIORITY_LABELS, ranker_choices


class PhaseSearchDialog(simpledialog.Dialog):
    def __init__(self, parent, options):
        self.options = options
        self.fields = {}
        super().__init__(parent, title=tr("Search settings"))

    def body(self, frame):
        rankers = {"": "Standard Match", **dict(ranker_choices())}
        if self.options.match_ranker and self.options.match_ranker not in rankers:
            plugin, version, _ = self.options.match_ranker.split(":")
            rankers[self.options.match_ranker] = f"{tr('Unavailable')}: {plugin} {version}"
        settings = (
            ("band_source", "Bands used for Match", MATCH_BAND_SOURCE_LABELS),
            ("peak_priority", "Raman peak priority", PEAK_PRIORITY_LABELS),
            ("match_ranker", "Primary Match ranking", rankers),
        )
        frame.columnconfigure(1, weight=1)
        for row, (field, label, choices) in enumerate(settings):
            ttk.Label(frame, text=tr(label)).grid(row=row, column=0, sticky="w", padx=8, pady=4)
            combo = ttk.Combobox(frame, state="readonly", width=25, values=tuple(tr(label) for label in choices.values()))
            keys = tuple(choices)
            combo.current(keys.index(getattr(self.options, field)))
            combo.grid(row=row, column=1, sticky="ew", padx=8, pady=4)
            self.fields[field] = combo, keys
        return self.fields["band_source"][0]

    def apply(self):
        self.result = {key: choices[combo.current()] for key, (combo, choices) in self.fields.items()}
