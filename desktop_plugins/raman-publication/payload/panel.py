"""Raman comparison panel. All controls and output use the host SDK."""
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
import re
import tarfile
from zipfile import BadZipFile

from vibrational_finder.plugin_api.artifacts import BandsResult, SpectrumResult
from vibrational_finder.plugin_api.background import ParameterSpec, SpectrumView
from vibrational_finder.plugin_api.common import BandView
from vibrational_finder.plugin_api.ui import (
    ActionBinding, ActionDescriptor, ActionResult, ChoiceParameter, FileParameter, HelpTopic, PanelDescriptor,
    PlotCurve, PlotLabel, PlotLayerData, PlotLayerDescriptor, PlotMarker, ShowPanelTable, ShowPlotLayer,
)
from vibrational_finder.plugins import Contribution

from .inputs import load_variants
from .reference import reference_json
from .mode_display import COLUMNS, annotations, low_area_rows, mode_label, mode_name, row_points, table_data
from .project_data import records, restore, save, snapshot
from .spectrum import porto, simulate


PANEL = "raman-publication.panel"
LAYER = "raman-publication.layer"
BUILD = "raman-publication.build"
RECALL = "raman-publication.recall"
AUTO = "Y/Z from X-cut name"
LINK = "Attach to experiment"
ESTIMATE = "Auto · tensors or bond estimate"
GUIDE = "On Phonix, sign in at https://phonix-db.org/download.html and download a material archive (e.g. mp-5730). Open the .tar.gz here. Without Raman tensors, compatible Γ vectors and a structure allow a bond estimate."
HELP_RU = "Войдите на https://phonix-db.org/download.html и скачайте архив материала по формуле или ID (например, mp-5730). Откройте .tar.gz без распаковки. Если нет Raman-тензоров, интенсивности можно оценить по структуре и векторам Γ. Для готовых тензоров используйте JSON или .rref. В оценке по связям учитываются соседи в пределах 1,12 ближайшего расстояния для каждого атома. Поляризуемость связи пропорциональна (I + nnᵀ)/r³. Используются исходные частоты и лоренцевы линии. У модели нет калибровки для конкретного материала. Без эксперимента для X → X по умолчанию выбрано YY. Выберите эксперимент для привязки. Оси X, Y, Z берутся из .evec. Указаны компоненты с вкладом от 20% в квадрат нормы вектора. Повороты применяются в порядке X, Y, Z. Угол из имени файла служит только меткой."
HELP_EN = GUIDE + " Supply Raman tensors in JSON or .rref. The estimate uses neighbors within 1.12 times each site’s nearest distance, a bond polarizability proportional to (I + nnᵀ)/r³, original frequencies and Lorentzian lines. It is not calibrated for the material. The X → X preview without an experiment defaults to YY. Select an experiment to attach the result. Axes in .evec with at least 20% of the squared vector norm are listed. Rotations apply in X, Y, Z order. The filename angle is a label only."


HELP_RU += (" Если частоты .bands расходятся с .evec, выберите «Γ из .evec» для частот и векторов из одного файла. "
            "Симметрия проверяется по операциям группы. Пустая ячейка означает нехватку данных. "
            "Назначения предварительные. Для изолированных тетраэдров T — трансляция, L — либрация, "
            "ν₁ и ν₃ — растяжения, ν₂ и ν₄ — деформации. Для сети ν означает изменение длины связи, ⊥ — поперечное движение. "
            "S — площадь линии в процентах от максимальной площади в выбранной геометрии. Выберите строку для подробностей. "
            "У вырожденных мод направления и площади отдельных компонент зависят от базиса. Сравнивайте сумму площадей.")
HELP_EN += (" If .bands and .evec disagree, select Γ from .evec to use frequencies and vectors from the same file. "
            "Symmetry requires verified operations. Missing values are shown as dashes. Assignments are tentative. "
            "For isolated tetrahedra T is translation, L libration, ν₁ and ν₃ stretching, ν₂ and ν₄ bending. "
            "For networks ν means bond stretching and ⊥ transverse motion. S is the line area relative to the strongest area "
            "in this geometry. Select a row for details. Individual directions and areas in degenerate subspaces depend on "
            "the basis. Compare summed areas.")


HELP_RU += (" Выберите строку для подсветки на графике или нажмите на пик либо его подпись. "
            "Повторный щелчок перебирает совпадающие моды. Частоты и площади округлены только в таблице.")
HELP_EN += (" Select a row to highlight its position, or click a peak or its label to select the row. "
            "Click again to cycle coincident modes. Only displayed frequencies and areas are rounded.")


def contributions():
    def choice(key, label, *options):
        return ChoiceParameter(key, label, options, options[0])

    def angle(prefix, axis, name):
        return ParameterSpec(prefix + axis, f"{name} {axis.upper()}, °", "number", 0., -360., 360., 1.)

    fields = (
        FileParameter("file", "Load…", ("gz", "tgz", "tar", "zip", "bands", "dat", "rref", "vsref", "json")),
        choice("table", "ALAMODE cell", "Primary", "2×2×1", "Primary · Γ from .evec", "2×2×1 · Γ from .evec"),
        choice("intensity", "Intensities", ESTIMATE, "File data only"),
        choice("sample", "Sample", "Single crystal", "Powder"),
        choice("polar", "Polarization", AUTO, "YY", "ZZ", "YZ", "ZY", "XX", "XY", "YX", "XZ", "ZX",
               "Y*", "Z*", "X*", "U*"),
        choice("beams", "Beams in → out", "X → X", "X → −X", "Y → Y", "Y → −Y", "Z → Z", "Z → −Z",
               "X → Y", "X → Z", "Y → X", "Y → Z", "Z → X", "Z → Y"),
        *(angle("i", axis, "Instrument") for axis in "xyz"),
        *(angle("c", axis, "Crystal") for axis in "xyz"),
        ParameterSpec("laser", "Laser, nm", "number", 532., 100., 5000., 1.),
        ParameterSpec("temp", "Temperature, K", "number", 300., 0., 5000., 1.),
        ParameterSpec("width", "FWHM, cm⁻¹", "number", 8., 0.75, 500., 0.25),
        choice("output", "Result", "Preview", LINK),
    )
    panel = PanelDescriptor(PANEL, "DFT → Raman", (BUILD, RECALL), description=GUIDE, target_id="sidebar.tab",
        help_ru=HelpTopic("Сравнение расчёта и выбранного спектра.", "Проверка положений и поляризации.", HELP_RU),
        help_en=HelpTopic("Compare a calculation with a measurement.", "Check positions and polarization.",
                          HELP_EN))
    return (
        Contribution("ui.panel", PANEL, panel.title, panel),
        Contribution("ui.plot_layer", LAYER, panel.title, PlotLayerDescriptor(LAYER, panel.title)),
        Contribution("ui.action", BUILD, "Plot", ActionBinding(ActionDescriptor(BUILD, "Plot",
                                                                                   parameters=fields, advanced_parameters=("ix", "iy", "iz", "cx", "cy", "cz")), Build())),
        Contribution("ui.action", RECALL, "Show attachment",
                     ActionBinding(ActionDescriptor(RECALL, "Show attachment"), Recall())),
    )


@lru_cache(maxsize=2)
def _load(path, size, mtime_ns, estimate_bonds, use_evec):
    return load_variants(path, estimate_bonds=estimate_bonds, use_evec=use_evec)


def settings(values, name, *, positions_only=False):
    marker = re.search(r"X-cut-([YZ])-([+-]?\d+(?:[.,]\d+)?)deg", name, re.I)
    pol = values["polar"]
    if pol == AUTO and not name and values["beams"] == "X → X" and not positions_only:
        pol = "YY"
    if pol == AUTO:
        if not marker and not positions_only:
            raise ValueError("Select polarization manually. The name contains no X-cut-Y or X-cut-Z.")
        pol = marker[1].upper() * 2 if marker else ""
    first, last = values["beams"].split(" → ")
    geometry = porto(f"{first}({pol}){last}")[0] if pol else "—"
    params = dict(geometry=geometry, sample_form="crystal" if values["sample"] in ("Single crystal", "Монокристалл") else "powder",
                  laser_nm=values["laser"], temperature_K=values["temp"], linewidth_cm1=values["width"])
    for axis in "xyz":
        params[f"instrument_{axis}_deg"] = values["i" + axis]
        params[f"orientation_{axis}_deg"] = values["c" + axis]
    if marker:
        params["filename_angle_deg"] = float(marker[2].replace(",", "."))
    return params


def calculate(dataset, params):
    if not any(m.tensors for m in dataset.modes):
        return (), (), [(m, None) for m in dataset.modes], dict(params, data_kind="phonon_positions")
    if dataset.member.endswith((".bands", ".evec")) and all(m.model for m in dataset.modes):
        from .bond_model import MODEL, SHELL
        params = dict(params, intensity_model=MODEL, shell_ratio=SHELL, profile="Lorentzian",
                      frequency_source="ALAMODE " + Path(dataset.member).suffix, motion_source="ALAMODE .evec")
    x, y, areas, info = simulate(
        dataset, params["geometry"], params["sample_form"],
        tuple(params[f"orientation_{axis}_deg"] for axis in "xyz"), params["laser_nm"], params["temperature_K"],
        params["linewidth_cm1"], 0., params.get("profile", dataset.line_shape), .25,
        instrument_angles=tuple(params[f"instrument_{axis}_deg"] for axis in "xyz"))
    if info["modes_without_tensors"]:
        known = iter(areas)
        areas = tuple(next(known) if m.tensors else (m, None) for m in dataset.modes)
    return x, y, areas, {**params, **info}


def show(request, dataset, params, *, attach=False, recalled=False):
    context = request.context
    selected = context.spectrum
    if attach and (not context.spectrum_id or not request.storage):
        return failure("Select an experiment and allow reading the spectrum and writing to the project.")
    if selected and selected.x_unit.lower().replace(" ", "") not in ("cm-1", "cm^-1", "cm⁻¹", "1/cm"):
        return failure("Comparison requires an axis in cm⁻¹.")
    try:
        x, y, areas, params = calculate(dataset, params)
    except (ValueError, OverflowError) as exc:
        return failure(exc)
    params.update(source=dataset.source, source_sha256=dataset.digest, archive_member=dataset.member)
    if y:
        params["band_intensity"] = "integrated_area"
    geometry = params["geometry"]
    powder = params["sample_form"] == "powder"
    material = "powder" if powder else "single crystal"
    title = f"{dataset.name} · {geometry} · {material}"
    if params.get("intensity_model"):
        title = "≈ I · " + title
    angle = params.get("filename_angle_deg")

    def description(ru):
        sample = ("порошок" if powder else "монокристалл") if ru else material
        name = (context.spectrum_name[:70] or dataset.name).removesuffix(" · основная")
        note = " · ".join(t for t in (name, geometry if geometry != "—" else "", sample) if t)
        if angle is not None:
            note += f" · {angle:g}°"
        if y or recalled:
            for key, label in (("instrument", "прибор" if ru else "instrument"),
                               ("orientation", "кристалл" if ru else "crystal")):
                angles = [params[f"{key}_{axis}_deg"] for axis in "xyz"]
                if not any(angles):
                    continue
                xyz = "/".join(f"{a:g}" for a in angles)
                note += f" · {label} {xyz}°"
        if y:
            if params.get("intensity_model"):
                note += (". Интенсивности оценены по связям. Частоты взяты из файла." if ru
                         else ". Bond-model intensity estimate. Frequencies are from the file.")
            elif params["tensor_method"] == "model":
                note += " · модельные тензоры" if ru else " · model tensors"
            else:
                note += " · Raman-тензоры" if ru else " · Raman tensors"
            if not any(y):
                note += ". Канал погашен." if ru else ". Extinguished channel."
        else:
            note += (". Линии показывают положения мод. Без тензоров интенсивности и зависимость от поляризации неизвестны."
                     if ru else ". Lines mark mode positions. Intensities and polarization dependence require tensors.")
        if dataset.member.endswith(".evec"):
            note += " · Γ (.evec)"
        elif dataset.member.endswith(".bands") and not any(m.direction or m.vibration for m in dataset.modes):
            note += (" Нет согласованных векторов. Попробуйте «Γ из .evec»." if ru
                     else " No matching vectors. Try Γ from .evec.")
        elif not y and params.get("bond_estimate_requested"):
            note += (" Для оценки нужны согласованные структура и векторы Γ." if ru
                     else " The estimate requires matching structure and Γ eigenvectors.")
        if attach:
            note = ("Привязано · " if ru else "Attached · ") + note
        elif recalled:
            note = ("Из проекта · " if ru else "From project · ") + note
        return note
    if attach:
        params.update(experiment_id=context.spectrum_id, experiment_name=context.spectrum_name[:180],
                      linked_at=datetime.now(timezone.utc).isoformat())
        title = f"{context.spectrum_name[:55]} · {title}"[:190]
        if y:
            request.storage.publish(title, SpectrumResult(SpectrumView(x, y, "cm-1", "a.u.")),
                                    parameters=params, link_selected=True)
        bands = tuple(BandView(m.frequency, area, params.get("effective_fwhm_cm1"), mode_name(m)[:120]) for m, area in areas)
        request.storage.publish(title + " · Γ", BandsResult(bands, "cm-1", "a.u." if y else ""),
                                parameters=params, link_selected=True)
        save(request.storage, snapshot(dataset, params))

    rows, details = table_data(areas, False)
    rows_ru, details_ru = table_data(areas, True)
    curves, markers, labels, points = (), (), (), ()
    if y:
        low, high = (min(selected.y), max(selected.y)) if selected else (0., 1.)
        scale = (high - low or 1.) / (max(y) or 1.)
        points = tuple((u, low + v * scale) for u, v in zip(x, y))
        curves = (PlotCurve(points),)
        x0, x1 = (min(selected.x), max(selected.x)) if selected else (x[0], x[-1])
        labels = annotations(areas, x, y, low, scale, (x0, x1))
        if params.get("intensity_model"):
            labels += (PlotLabel(x0 + .12*(x1-x0), low + .93*(high-low), f"≈ I · {geometry}"),)
    else:
        markers = tuple(PlotMarker(m.frequency) for m, _ in areas)
        lo, hi = (min(selected.y), max(selected.y)) if selected else (0., 1.)
        labels = tuple(mode_label(m, lo + .86*(hi-lo)) for m, _ in areas
                       if len(areas) <= 24 or m.code or m.symmetry)[:256]
    units = (selected.x_unit, selected.y_unit) if selected else ("cm-1", "a.u.")
    layer = PlotLayerData(*units, curves, markers, labels, standalone=selected is None)
    table = ShowPanelTable(PANEL, f"{description(False)}\nModes · {len(rows)}", COLUMNS, rows,
                           caption_ru=f"{description(True)}\nМоды · {len(rows)}",
                           rows_ru=rows_ru, details=details, details_ru=details_ru,
                           plot_layer_id=LAYER, plot_points=tuple(row_points(areas, x, points, labels)),
                           low_area_rows=low_area_rows(areas),
                           reference_json=reference_json(dataset, params, x, y, areas))
    return ActionResult((ShowPlotLayer(LAYER, layer), table))


def failure(message):
    text = str(message)[:420] or "Could not read the file."
    return ActionResult((ShowPanelTable(PANEL, text, COLUMNS, ()),))


class Build:
    def invoke(self, request, context):
        values = request.parameters
        try:
            path = Path(values["file"])
            info = path.stat()
            estimate = values.get("intensity", ESTIMATE) == ESTIMATE
            use_evec = values["table"].endswith(".evec")
            datasets = _load(path, info.st_size, info.st_mtime_ns, estimate, use_evec)
            if use_evec:
                datasets = tuple(d for d in datasets if d.member.endswith(".evec"))
                if not datasets:
                    return failure("No matching Γ eigenvector block for this cell.")
            dataset = datasets[0]
            if values["table"].startswith("2×2×1"):
                dataset = next((d for d in datasets if "harmonic_sc_2x2x1" in d.member.split("/")), None)
                if dataset is None:
                    return failure("No 2×2×1 table in this file. Select the primary cell.")
            elif use_evec and "harmonic" not in dataset.member.split("/"):
                return failure("No matching Γ eigenvector block for this cell.")
            params = settings(values, request.context.spectrum_name, positions_only=not any(m.tensors for m in dataset.modes))
            if estimate and not any(m.tensors for m in dataset.modes):
                params["bond_estimate_requested"] = True
            # Errors before publication can be displayed safely. Storage failures
            # must propagate so that the host discards the entire transaction.
        except (OSError, ValueError, KeyError, TypeError, IndexError, BadZipFile, tarfile.TarError) as exc:
            return failure(exc)
        return show(request, dataset, params, attach=values["output"] == LINK)


class Recall:
    def invoke(self, request, context):
        if request.storage is None or not request.context.spectrum_id:
            return failure("Select an experiment and allow reading the project.")
        options = [item for item in records(request.storage)
                   if item["parameters"].get("experiment_id") == request.context.spectrum_id]
        if not options:
            return failure("This experiment has no saved attachment.")
        dataset, params = restore(max(options, key=lambda o: o["parameters"].get("linked_at", "")))
        return show(request, dataset, params, recalled=True)
