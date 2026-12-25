"""Shared settings session. Frontends own widgets, the application owns choices and persistence."""
from __future__ import annotations

from dataclasses import dataclass
import platform
from zipfile import BadZipFile

from . import processing_defaults, storage_settings as storage
from .interface_settings import InterfaceSettings, SCALE_LABELS
from vibrational_finder import component_updates as updates
from vibrational_finder.component_store import RUNNING
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.interface_model import shortcuts
from vibrational_finder.interface_model.plugin_permissions import permission_labels
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.plot_appearance import PLOT_APPEARANCE, appearance_form_values
from vibrational_finder.instruments import InstrumentDraft, LASERS
from vibrational_finder.metadata import APP_VERSION, HOST_VERSION
from vibrational_finder.plot_appearance_preferences import default_plot_appearance, save_plot_defaults
from vibrational_finder.plot_export.options import PlotExportFormat, PlotExportOptions, TEXT_MODE_LABELS
from vibrational_finder.plot_export.preferences import (
    EXPORT_DEFAULT, label_language, read_publication_preferences, save_publication_preferences,
)
from vibrational_finder.plugins.package_store import (
    BACKGROUND_WORKER_RUNTIME, PluginStore, read_installed_package, read_installed_manifest,
)
from vibrational_finder.plugins.permissions import PermissionStore, TRUSTED_PYTHON


@dataclass(frozen=True)
class Page:
    id: str
    title: str
    symbol: str
    color: str
    hint: str = ""
    keywords: tuple = ()


PAGES = (
    Page("interface", "Interface", "▥", "#256cc3", keywords=("Language", "Shell", *SCALE_LABELS.values())),
    Page("plot", "Graphs", "∿", "#147d67",
         "Changes apply to the current graph and become defaults for new projects. Use View → Plot settings for this project only."),
    Page("instruments", "Instruments", "⚙", "#32788d",
         "Enter an instrument name and an optional laser wavelength. Saving changes the presets for future imports only.",
         ("Instrument settings", "Excitation wavelength (nm)", "Laser wavelength (nm)", *LASERS)),
    Page("processing", "Processing", "⌗", "#ad621d",
         "Only authorized methods are offered. Defaults apply when opening a new editor. Configure the active spectrum in Processing."),
    Page("export", "Export", "↑", "#117994",
         "Initial settings for publication figures. Height follows the plot aspect ratio."),
    Page("shortcuts", "Keyboard shortcuts", "⌨", "#6750ac",
         "Select a field and press a shortcut. Backspace or Delete clears it. Changes take effect after saving.",
         ("Menu commands", "Processing commands")),
    Page("permissions", "Permissions", "✓", "#505ab3",
         "Permissions apply to the selected plugin build. Restart Raman to reload changed plugins.", ("Plugins",)),
    Page("updates", "Updates", "↓", "#2866b1",
         "At most once a day Raman checks for shell, Scientific Core and plugin updates at startup."),
    Page("storage", "Storage", "▤", "#267178",
         "Projects, personal databases, installed plugins and the shared environment are protected.",
         ("AppData", "Program Files", "Downloads", "Logs", "Regenerable cache", "Sci · env")),
    Page("about", "About", "?", "#536575", keywords=("Version", "Scientific Core", "Python", "Qt", "Tk")),
)
_QUICK = ("grid_visible", "observed_width", "calculated_width", "label_font_size", "tick_font_size",
          "legend_visible", "legend_font_size", "layer_peak_labels_visible")
_PLOT = {f.key: (group, f) for _, sections in PLOT_APPEARANCE for group, fields in sections for f in fields}
ERRORS = (OSError, ValueError, TypeError, RuntimeError, BadZipFile, RecursionError)
ACTIONS = {
    "processing": ("Save and open processing", Command.SHOW_PROCESSING),
    "updates": ("Save and check for updates", Command.CHECK_UPDATES),
    "permissions": ("Save and open plugin center", Command.MANAGE_PLUGINS),
}


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    default: object
    bounds: tuple = ()
    choices: tuple = ()
    group: str = ""
    color: bool = False


def plot_fields():
    """Reuse every field and validator from the project plot editor exactly once."""
    for key in dict.fromkeys((*_QUICK, *_PLOT)):
        group, f = _PLOT[key]
        if group in {"Bottom", "Top", "Left", "Right"}:
            group += " axis"
        yield Field(key, "Show grid" if key == "grid_visible" else f.label, f.default,
                    f.bounds, f.choices, "General" if key in _QUICK else group, f.color)


@dataclass
class Access:
    store: object
    entry: object
    info: object
    initial: dict
    values: dict
    labels: dict
    notice: str

    @classmethod
    def load(cls, store, entry):
        info = read_installed_manifest(entry.path)
        if (info.id, info.version) != (entry.id, entry.version):
            raise ValueError(tr("The selected plugin has changed."))
        policy = PermissionStore(store.root)
        scope, = info.permissions
        labels = {scope: tr("Allow Python code for this build" if scope == TRUSTED_PYTHON
                            else "Allow ranking Match candidates")}
        values = {scope: policy.allowed(info.identity, scope)}
        grants = policy.allowed_contributions(info.identity)
        for key, label in permission_labels(info).items():
            labels[key] = label
            values[key] = key in grants
        notice = (tr("Only trust code you have reviewed. Python plugins can access your files and network. These controls are not a sandbox.")
                  if scope == TRUSTED_PYTHON else "")
        return cls(store, entry, info, values.copy(), values, labels, notice)

    def verify(self):
        if self.entry not in self.store.installed() or read_installed_package(self.entry.path)[0].identity != self.info.identity:
            raise ValueError(tr("The selected plugin has changed."))
        if self.initial != Access.load(self.store, self.entry).initial:
            raise ValueError(tr("Permissions changed. Reopen settings."))

    def apply(self):
        self.verify()
        policy = PermissionStore(self.store.root)
        identity = self.info.identity
        scope, = self.info.permissions
        if not self.values[scope]:
            policy.set_allowed(identity, scope, False)
        policy.set_allowed_contributions(identity, {k: self.values[k] for k in self.initial if k != scope})
        if self.values[scope]:
            policy.set_allowed(identity, scope, True)
        self.initial = self.values.copy()


def plugin_access():
    root = app_data_root()
    result = {}
    for store in (PluginStore(root / "plugins"),
                  PluginStore(root / "plugin-workers/background-v1", runtime=BACKGROUND_WORKER_RUNTIME)):
        for entry in store.installed():
            try:
                access = Access.load(store, entry)
                result[f"{entry.id} · {entry.version}"] = access
            except ERRORS as exc:
                result[entry.id] = str(exc)
    result["Raman · Qt"] = tr("Bundled component. No additional permissions required.")
    result[tr("Russian language")] = tr("Bundled component. No additional permissions required.")
    return result


class ProgramSettings(InterfaceSettings):
    def __init__(self, appearance, menus):
        super().__init__()
        self.pages = PAGES
        self.commands = shortcuts.commands(menus)
        self.keys = shortcuts.read(self.commands)
        self.original_keys = self.keys.copy()
        self.access = None
        self.instrument_draft = None
        self.storage = None
        self.storage_job = None
        self.storage_status = ""
        self.fields = {
            "plot": tuple(plot_fields()),
            "processing": tuple(Field(k, label, default, choices=choices,
                                      group="Method providers" if k.endswith(".provider") else "Built-in methods")
                                for k, label, default, choices in processing_defaults.options()),
            "export": (
                Field("format", "Default format", "svg", choices=tuple((f.value, f.name) for f in PlotExportFormat)),
                Field("width_mm", "Figure width (mm)", EXPORT_DEFAULT.width_mm, (1., 2000., .1)),
                Field("dpi", "PNG / JPG resolution (dpi)", 600, (72, 2400, 1)),
                Field("jpeg_quality", "JPEG quality", 95, (1, 100, 1)),
                Field("svg_text_mode", "SVG text", "editable", choices=tuple(TEXT_MODE_LABELS.items())),
                Field("language", "Axis label language", "plot",
                      choices=(("plot", "As displayed"), ("en", "English"), ("ru", "Русский"))),
            ),
            "updates": (Field("startup", "Check for updates at startup", True),),
        }
        options, _ = read_publication_preferences()
        self.export = options or EXPORT_DEFAULT
        self.saved_processing = processing_defaults.read()
        self.initial = {
            "plot": appearance_form_values(appearance),
            "export": {f.key: label_language() if f.key == "language" else getattr(self.export, f.key)
                       for f in self.fields["export"]},
            "processing": {f.key: self.saved_processing.get(f.key, f.default)
                           if self.saved_processing.get(f.key) in dict(f.choices) else f.default
                           for f in self.fields["processing"]},
            "updates": {"startup": bool(updates.preferences().get("startup", True))},
        }
        self.values = {page: {f.key: self.initial[page][f.key] for f in fields} for page, fields in self.fields.items()}
        self.changed_grants = False
        self.refresh_keys = False
        self.reset_pages = set()

    def instruments(self):
        if self.instrument_draft is None:
            self.instrument_draft = InstrumentDraft()
        return self.instrument_draft

    def plot_group(self, query):
        if not query.strip():
            return None
        for field in self.fields["plot"]:
            words = (field.group, field.label, *(label for _, label in field.choices))
            if self._matches(words, query):
                return field.group
        return None

    def reset_page(self, page):
        self.reset_pages.add(page)
        self.values[page].update({field.key: field.default for field in self.fields[page]})

    def matches(self, page, query):
        words = [page.title, page.hint, *page.keywords]
        for spec in self.fields.get(page.id, ()):
            words += [spec.group, spec.label, *(label for _, label in spec.choices)]
        if page.id == "shortcuts":
            words.extend(item.label for item in self.commands)
        return self._matches(words, query)

    @staticmethod
    def _matches(words, query):
        haystack = " ".join(f"{word} {tr(word)}" for word in words).casefold()
        return all(s in haystack for s in query.casefold().split())

    def filter_pages(self, query, current):
        matches = [p for p in self.pages if self.matches(p, query)]
        if query.strip():
            titles = [p for p in matches if query.strip().casefold() in tr(p.title).casefold()]
            if titles:
                return matches, titles[0]
        return matches, next((p for p in matches if p.id == current), matches[0] if matches else None)

    def plugins(self):
        if self.access is None:
            self.access = plugin_access()
        return self.access

    def key_matches(self, item, query):
        source = f"{tr(item.group)} {tr(item.label)} {shortcuts.display(self.keys[item.command])}"
        return query.casefold() in source.casefold()

    @staticmethod
    def invoke(presentation, command):
        group = next(group for group in presentation.menus if any(e.command == command for e in group.entries))
        presentation.callback("menu." + group.id, command)()

    def versions(self, shell, version):
        return (("Raman Phase Finder", HOST_VERSION), ("Shell", APP_VERSION), ("Scientific Core", RUNNING["core"]),
                ("Python", platform.python_version()), (shell, version))

    @staticmethod
    def libraries():
        from importlib.metadata import PackageNotFoundError, version
        from vibrational_finder.io.xy_loader import supported_spectrum_extensions
        lines = []
        for package in ("numpy", "scipy", "pybaselines", "pyarrow", "ramanchada2", "PySide6", "pyqtgraph"):
            try:
                lines.append(f"{package}   {version(package)}")
            except PackageNotFoundError:
                lines.append(f"{package}   —")
        return "\n".join(lines) + "\n\n" + ", ".join(supported_spectrum_extensions()) + "\n\nSVG · PDF · PNG · JPG"

    def scan(self):
        if self.storage_job is None:
            self.storage_status = ""
            self.storage_job = storage.background(storage.inventory)

    def remove(self, selected):
        if self.storage and self.storage_job is None and selected:
            self.storage_job = storage.background(storage.clean, self.storage, frozenset(selected))

    def ready(self):
        if self.storage_job is None:
            return True
        if not self.storage_job.done():
            return False
        task, self.storage_job = self.storage_job, None
        try:
            result = task.result()
            if isinstance(result, storage.Report):
                self.storage = result
                return True
            self.storage_status = result
            self.storage_job = storage.background(storage.inventory)
            return False
        except ERRORS as exc:
            self.storage_status = str(exc)
            self.storage = None
            return True

    def changes(self, section):
        return {key: v for key, v in self.values[section].items()
                if section in self.reset_pages or v != self.initial[section][key]}

    def commit(self, frontend, russian, scale, apply_plot):
        shortcuts.validate(self.commands, self.keys)
        if self.instrument_draft is not None:
            try:
                self.instrument_draft.changes()
            except ValueError as exc:
                raise ValueError(tr(str(exc))) from exc
        for section, fields in self.fields.items():
            changes = self.changes(section)
            for spec in fields:
                if spec.key not in changes:
                    continue
                v = self.values[section][spec.key]
                if section == "plot":
                    try:
                        self.values[section][spec.key] = _PLOT[spec.key][1].parse(v)
                    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
                        label = f"{tr(spec.group)} · {tr(spec.label)}"
                        raise ValueError(tr("Invalid value for {field}.").format(field=label)) from exc
                    continue
                if (spec.choices and v not in dict(spec.choices)
                        or spec.bounds and not spec.bounds[0] <= v <= spec.bounds[1]
                        or isinstance(spec.default, bool) and type(v) is not bool):
                    raise ValueError(tr(spec.label))
        grants = [p for p in (self.access or {}).values() if isinstance(p, Access) and p.values != p.initial]
        for plugin in grants:
            plugin.verify()
        if changes := self.changes("plot"):
            if apply_plot(changes) is False:
                raise ValueError(tr("Could not apply plot settings."))
            save_plot_defaults({**default_plot_appearance(), **changes})
        if self.instrument_draft is not None:
            self.instrument_draft.commit()
        if self.changes("export"):
            values = self.values["export"].copy()
            language = values.pop("language")
            height = values["width_mm"] * self.export.height_mm / self.export.width_mm
            export = PlotExportOptions(**values, height_mm=height)
            save_publication_preferences(export, read_publication_preferences()[1], language=language)
        if self.changes("processing"):
            processing_defaults.save({**processing_defaults.read(), **self.changes("processing")})
        if changes := self.changes("updates"):
            updates.save(**changes)
        if self.keys != self.original_keys:
            shortcuts.save(self.commands, self.keys)
            self.refresh_keys = True
        for plugin in grants:
            plugin.apply()
            self.changed_grants = True
        if (frontend, russian, scale) != (self.frontend, self.russian, self.scale):
            return super().save(frontend, russian, scale)
        return ""
