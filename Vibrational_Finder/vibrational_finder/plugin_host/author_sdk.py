"""Self-contained, offline authoring reference for this Finder build."""

from dataclasses import fields, is_dataclass
from enum import Enum
from inspect import isfunction, signature
import json
from pathlib import Path
import re
from types import MappingProxyType

from vibrational_finder.metadata import APP_VERSION
from vibrational_finder.plugin_api import (
    analysis, artifacts, background, common, custom_analysis, data, data_access,
    frontend, processing, runtime, ui, workflow,
)
from vibrational_finder.plugin_api.contracts import SLOT_CONTRACTS
from vibrational_finder.plugin_host.method_catalog import build_method_catalog
from vibrational_finder.plugin_host.scientific_executor import builtin_method_descriptors
from vibrational_finder.plugins import API_VERSION


_RESOURCES = Path(__file__).parent.parent / "resources"
_SDK_MODULES = (
    analysis, artifacts, background, common, custom_analysis, data, data_access,
    frontend, processing, runtime, ui, workflow,
)
_ROUTES = {
    "data.importer": "trusted ZIP / restart; import a chosen spectrum file",
    "data.reference_source": "trusted ZIP / restart; implement search and fetch",
    "data.reference_codec": "trusted ZIP; construct ReferenceCodec; focused live refresh supported",
    "processing.baseline": "worker ZIP; use the JSON estimate contract",
    "processing.smoothing": "worker ZIP; use the JSON smooth contract",
    "processing.band_detection": "worker ZIP; use the JSON detect contract",
    "processing.transform": "trusted ZIP; scoped workflow and runtime method, not a desktop control replacement",
    "processing.peak_shape": "host evaluator only; the desktop phase fitter uses legacy peak_shape instead",
    "analysis.match": "worker ZIP; use the JSON scorer, not the typed prototype or match_ranker",
    "analysis.gain": "trusted ZIP; scoped workflow/runtime and manual preview, not stock Gain replacement",
    "analysis.deconvolution": "trusted ZIP; scoped manual preview, not the stock phase fit",
    "analysis.quantification": "trusted ZIP; scoped manual preview",
    "analysis.custom": "worker ZIP; use the JSON named artifact contract",
    "ui.action": "trusted ZIP; register ActionBinding rather than just ActionDescriptor",
    "ui.panel": "trusted ZIP; declarative host-rendered panel",
    "ui.menu": "trusted ZIP; declarative placement for action IDs",
    "ui.plot_layer": "trusted ZIP; declarative overlay, not a plotting widget",
    "ui.workspace": "trusted ZIP; declarative supported views, not main layout replacement",
    "ui.frontend": "separate distribution; Python entry point raman_phase_finder.frontend.v1, not a ZIP contribution",
    "export.format": "trusted ZIP / restart; return bytes and a filename hint, host writes the file",
    "workflow.pipeline": "trusted ZIP or standalone recipe; typed bindings, no autorun",
}
PLUGIN_AUTHOR_SDK_PROFILES = MappingProxyType({
    "signal": "Mini — background, smoothing and bands",
    "match": "Mini — Match scoring and reranking",
    "custom": "Mini — custom scientific results",
    "data": "Mini — import, export and reference data",
    "science": "Mini — typed analysis and peak shapes",
    "ui": "Mini — actions, panels and workflows",
    "frontend": "Mini — separate desktop frontend",
    "full": "Full — all plugin contracts",
})
_PROFILE_SLOTS = {
    "signal": {"processing.baseline", "processing.smoothing", "processing.band_detection"},
    "match": {"analysis.match"},
    "custom": {"analysis.custom"},
    "data": {"data.importer", "data.reference_source", "data.reference_codec", "export.format"},
    "science": {"processing.transform", "processing.peak_shape", "analysis.gain",
                "analysis.deconvolution", "analysis.quantification"},
    "ui": {"ui.action", "ui.panel", "ui.menu", "ui.plot_layer", "ui.workspace", "workflow.pipeline"},
    "frontend": {"ui.frontend"},
}
_TRUSTED_HEADING = "TRUSTED PYTHON ZIP: TYPED ADAPTERS, UI AND WORKFLOWS"
_TYPED_ALIASES = "In the typed reference below"
_WORKER_SIGNAL = "Signal workers: baseline, smoothing and bands"
_WORKER_MATCH = "Match scorer worker"
_WORKER_CUSTOM = "Custom artifact workers"
_WORKER_LINEAR = "Data-only Match ranker"
_WORKER_EXAMPLE = "Example worker recipe (JSON):"
_SPECTRUM_WIRE = (
    "Spectrum JSON: {x, y, x_unit, y_unit}. x and y are nonempty paired numeric lists "
    "(at most 32,768 points); the units are strings. Keep original order and units.\n"
    "Full band records: {position, intensity, width, mode, vibration, uncertainty, prominence, confidence}. "
    "Only position is always non-null; width, uncertainty and prominence are nonnegative and confidence lies in [0,1]."
)


def _describe(cls: type) -> list[str]:
    module = cls.__module__.removeprefix("vibrational_finder.plugin_api.")
    if is_dataclass(cls):
        constructors = [f"{cls.__name__}{signature(cls)}"]
        constructors.extend(f"read-only {f.name}: {f.type}" for f in fields(cls) if not f.init and not f.name.startswith("_"))
    elif issubclass(cls, Enum):
        constructors = [f"{cls.__name__} values: " + ", ".join(repr(item.value) for item in cls)]
    else:
        constructors = [f"{cls.__name__} protocol:"]
        constructors.extend(f"  {name}{signature(member.fget)}" for name, member in vars(cls).items()
                            if isinstance(member, property) and member.fget and not name.startswith("_"))
        constructors.extend(f"  def {name}{signature(member)}" for name, member in vars(cls).items()
                            if isfunction(member) and (not name.startswith("_") or name == "__call__"))
    return [f"[plugin_api.{module}]", *constructors]


def _typed_reference(slot_ids: set[str] | None = None) -> str:
    known = {
        name: obj for module in _SDK_MODULES for name, obj in vars(module).items()
        if not name.startswith("_") and isinstance(obj, type)
        and obj.__module__.startswith("vibrational_finder.plugin_api.")
    }
    queue = [spec.interface for spec in SLOT_CONTRACTS.values()
             if slot_ids is None or spec.id in slot_ids]
    if slot_ids is None or ui.UI_ACTION_SLOT in slot_ids:
        queue.extend((
            ui.ActionBinding, ui.ResumableActionHandler, ui.OpenPanel, ui.ShowArtifact,
            ui.ShowPlotLayer, runtime.RuntimeInvoke, data_access.DataAccess, common.ComputeContext,
            artifacts.SpectrumResult, artifacts.BandsResult, artifacts.ScalarResult, artifacts.TableResult,
            artifacts.ReferenceSetResult, artifacts.AcceptedPhasesResult,
        ))
    seen = set()
    lines = ["PYTHON SDK TYPE REFERENCE (constructor signatures; not worker JSON)"]
    for cls in queue:
        if cls in seen:
            continue
        seen.add(cls)
        description = _describe(cls)
        lines.extend(("", *description))
        names = dict.fromkeys(re.findall(r"\b[A-Z][A-Za-z0-9_]*\b", "\n".join(description[1:])))
        queue.extend(known[name] for name in names if name in known and known[name] not in seen)
    return "\n".join(lines)


def _slot_reference(slot_ids: set[str] | None = None) -> str:
    slots = ["SUPPORTED ROUTES AND DECLARED SLOT CONTRACTS"]
    for spec in SLOT_CONTRACTS.values():
        if slot_ids is None or spec.id in slot_ids:
            slots.append(f"{spec.id} (v{spec.version}) — {_ROUTES.get(spec.id, 'declared; no authoring route listed')} "
                         f"[{spec.interface.__name__}]")
    return "\n".join(slots)


def _mini_worker(profile: str, workers: str) -> str:
    common_wire = workers.split(_WORKER_SIGNAL, 1)[0].strip()
    if profile == "signal":
        sections = (workers.split(_WORKER_MATCH, 1)[0].strip(), _WORKER_EXAMPLE + workers.split(_WORKER_EXAMPLE, 1)[1])
    elif profile == "match":
        scorer = _WORKER_MATCH + workers.split(_WORKER_MATCH, 1)[1].split(_WORKER_CUSTOM, 1)[0]
        linear = _WORKER_LINEAR + workers.split(_WORKER_LINEAR, 1)[1].split(_WORKER_EXAMPLE, 1)[0]
        sections = (common_wire, _SPECTRUM_WIRE, scorer.strip(), linear.strip())
    else:
        custom = _WORKER_CUSTOM + workers.split(_WORKER_CUSTOM, 1)[1].split(_WORKER_LINEAR, 1)[0]
        sections = (common_wire, _SPECTRUM_WIRE, custom.strip())
    return "\n\n".join(sections)


def _mini_typed(profile: str, guide: str) -> str:
    trusted = _TRUSTED_HEADING + guide.split(_TRUSTED_HEADING, 1)[1]
    intro, _, sections = trusted.partition("\n- Data:")
    selected = {
        "data": ("Data:",),
        "science": ("Science:", "Legacy:"),
        "ui": ("UI:", "Action capabilities:", "Workflow:"),
        "frontend": ("Frontend:",),
    }[profile]
    topics = ("Data:" + sections.split(_TYPED_ALIASES, 1)[0].rstrip()).split("\n- ")
    aliases = _TYPED_ALIASES + guide.split(_TYPED_ALIASES, 1)[1].split("The stock JSON catalog", 1)[0].strip("\n")
    return "\n\n".join((intro.strip(), "\n".join("- " + t.rstrip() for t in topics if t.startswith(selected)),
                         aliases.strip()))


def render_plugin_author_sdk(profile: str = "full") -> str:
    """Return an offline authoring reference, not a task, prompt or project export."""
    if profile not in PLUGIN_AUTHOR_SDK_PROFILES:
        raise ValueError(f"Unknown SDK profile: {profile!r}")
    header = f"Raman Phase Finder {APP_VERSION} — Plugin Author SDK\nPlugin API: {API_VERSION}; TXT format: 1"
    guide = (_RESOURCES / "plugin-author-guide.txt").read_text(encoding="utf-8").strip()
    if profile == "full":
        workers = (_RESOURCES / "plugin-author-worker-guide.txt").read_text(encoding="utf-8").strip()
        catalog = json.dumps(build_method_catalog(builtin_method_descriptors()), allow_nan=False, ensure_ascii=False,
                             separators=(",", ":"))
        parts = (header, guide, _slot_reference(), workers, _typed_reference(), "STOCK METHOD CATALOG (JSON)\n" + catalog)
    else:
        slots = _PROFILE_SLOTS[profile]
        intro = guide.split(_TRUSTED_HEADING, 1)[0].strip()
        if profile in {"signal", "match", "custom"}:
            # Worker recipes cannot declare the trusted desktop plugin's runtime.
            before, divider, rest = intro.partition("For trusted Python plugins,")
            if divider and "Standalone packer (Python):" in rest:
                intro = before + rest[rest.index("Standalone packer (Python):"):]
        parts = (header + f"\n{PLUGIN_AUTHOR_SDK_PROFILES[profile]}", intro, _slot_reference(slots))
        if profile in {"signal", "match", "custom"}:
            workers = (_RESOURCES / "plugin-author-worker-guide.txt").read_text(encoding="utf-8").strip()
            parts += (_mini_worker(profile, workers),)
        else:
            parts += (_mini_typed(profile, guide), _typed_reference(slots))
    if profile == "full" or "ui.action" in _PROFILE_SLOTS[profile]:
        parts += ("""OFFLINE CONTEXT HELP (Qt and Tk)
from vibrational_finder.plugin_api.ui import HelpTopic, ActionDescriptor
command = ActionDescriptor("example.inspect", "Inspect",
    help_en=HelpTopic("Shows band positions.", "Check assignments.", "Select a spectrum and run Inspect.", "Inspect"),
    help_ru=HelpTopic("Показывает положения полос.", "Для проверки назначений.", "Выберите спектр и нажмите Inspect.", "Проверка"))
Use these optional trailing keyword arguments on ActionDescriptor, PanelDescriptor and WorkspaceDescriptor.
Keep the normal registration, placement and permission declarations. No extra slot or permission is needed.
Each section is plain text (1–1600 characters). An optional title (up to 120 characters) overrides the label.
Supply both languages. If one is missing the other is used. Reading help never calls the action.
Help > Manual includes topics for available plugin views. A panel and its actions can show local ? buttons.
Use getattr(ui, "HelpTopic", None) to detect support before passing these keywords to older hosts.""",)
    return "\n\n".join(parts) + "\n"
