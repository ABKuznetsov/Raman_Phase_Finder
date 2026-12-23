"""Tk overlay that renders the detached band card and its local trace."""

import tkinter as tk
from tkinter import ttk

from vibrational_finder.interface_model.bands import (
    BAND_CARD_FIELDS, BAND_PROFILE_COLOR, band_card_values, band_profile_ranges,
)
from vibrational_finder.plugin_api.plot_bands import BandCardView

from .language import caption, watch


class BandInformationCard(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, style="Frame.TFrame", padding=8)
        self.model: BandCardView | None = None
        self.columnconfigure(1, weight=1)

        title = caption(ttk.Label(self, font="TkHeadingFont"), "Band information")
        title.grid(row=0, column=0, sticky="w")
        self.close_button = ttk.Button(self, text="×", width=3, command=self.hide)
        self.close_button.grid(row=0, column=1, sticky="e")
        self.local_plot = tk.Canvas(self, width=260, height=100, background="white", highlightthickness=0)
        self.local_plot.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(5, 6))
        self.local_plot.bind("<Configure>", self._draw_profile)

        self.values = {}
        for row, (key, label) in enumerate(BAND_CARD_FIELDS, start=2):
            caption(ttk.Label(self), label).grid(row=row, column=0, sticky="nw", padx=(0, 9), pady=1)
            value = ttk.Label(self, text="—", wraplength=176, justify="left")
            value.grid(row=row, column=1, sticky="nw", pady=1)
            self.values[key] = value
        watch(self, "band-card", lambda card: card._render_values(), initial=False)

    def set_view(self, model: BandCardView | None) -> None:
        if model == self.model:
            return
        previous = self.model.profile if self.model else None
        self.model = model
        if model is None:
            self.hide()
        else:
            self._render_values()
        if previous != (model.profile if model else None):
            self._draw_profile()

    def show_anchored(self) -> None:
        if self.model is not None:
            self.place(relx=1.0, x=-18, y=52, anchor="ne")
            self.lift()

    def hide(self) -> None:
        self.place_forget()

    def _render_values(self) -> None:
        if self.model is not None:
            for key, text in band_card_values(self.model).items():
                self.values[key].configure(text=text)

    def _draw_profile(self, _event=None) -> None:
        canvas = self.local_plot
        canvas.delete("all")
        profile = self.model.profile if self.model else None
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if profile is None or min(width, height) <= 1:
            return
        (xmin, xmax), (ymin, ymax) = band_profile_ranges(profile)
        coordinates = [
            coordinate
            for x, y in zip(profile.x, profile.y, strict=True)
            for coordinate in ((x - xmin) / (xmax - xmin) * width, (ymax - y) / (ymax - ymin) * height)
        ]
        if len(coordinates) == 2:
            x, y = coordinates
            canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=BAND_PROFILE_COLOR, outline="")
        else:
            canvas.create_line(*coordinates, fill=BAND_PROFILE_COLOR, width=1.5)
