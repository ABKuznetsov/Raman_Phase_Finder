"""Declarative control layout shared by all Raman map renderers."""

from dataclasses import replace

from vibrational_finder.plugin_api.frontend import FrontendCapabilities, MapControl, MapScreenSpec


MAP_SCREEN = MapScreenSpec(rows=(
    (MapControl("load", "button", "Import NPY…", "idle"),
     MapControl("maps", "choice", when="idle", expand=True),
     MapControl("depth", "choice"), MapControl("plane", "button", "Hide section"),
     MapControl("volume", "button", "3D section"),
     MapControl("remove", "button", "Remove map")),
    (MapControl("interval", "label", "Band (cm⁻¹)"),
     MapControl("low", "entry", submit="band"), MapControl("high", "entry", submit="band"),
     MapControl("band", "button", "Update map"), MapControl("info", "label", expand=True)),
    (MapControl("plot", "canvas", when="always", expand=True),),
    (MapControl("hint", "label", "Click a pixel or drag a rectangle to preview its mean spectrum.", expand=True),
     MapControl("selection", "label"), MapControl("whole", "button", "Whole map"),
     MapControl("origin", "button", "Value origin"),
     MapControl("coordinates", "button", "Coordinates…")),
    (MapControl("status", "status", expand=True), MapControl("stop", "button", "Stop", "busy"),
     MapControl("cancel", "button", "Cancel", "always"), MapControl("keep", "button", "Keep maps", "idle"),
     MapControl("add", "button", "Add spectrum to project")),
))


def adapt_maps(spec: MapScreenSpec, capabilities: FrontendCapabilities) -> MapScreenSpec:
    if capabilities == FrontendCapabilities():
        return spec
    rows = []
    for row in spec.rows:
        controls = []
        for item in row:
            if (item.id == "load" and not capabilities.file_picker or
                    item.id == "coordinates" and not capabilities.text_prompt):
                continue
            if not capabilities.canvas:
                if item.id in ("volume", "plane"):
                    continue
                if item.kind == "canvas":
                    item = MapControl("summary", "label", expand=True)
                elif item.id == "hint":
                    item = replace(item, label="Selected spectrum")
            controls.append(item)
        if controls:
            rows.append(tuple(controls))
    return replace(spec, rows=tuple(rows))
