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
from vibrational_finder.plugin_api import search
from vibrational_finder.plugin_host.method_catalog import build_method_catalog
from vibrational_finder.plugin_host.scientific_executor import builtin_method_descriptors
from vibrational_finder.plugins import API_VERSION


_RESOURCES = Path(__file__).parent.parent / "resources"
_SDK_MODULES = (
    search,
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
    **dict.fromkeys(search.STAGES, "trusted local Python provider, registered in PluginRegistry"),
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

_ROUTES_RU = {
    "data.importer": "доверенный ZIP, перезапуск, импорт выбранного файла спектра",
    "data.reference_source": "доверенный ZIP, перезапуск, поиск и загрузка эталонов",
    "data.reference_codec": "доверенный ZIP, создание ReferenceCodec с обновлением без перезапуска",
    "processing.baseline": "отдельный процесс, функция estimate, обмен через JSON",
    "processing.smoothing": "отдельный процесс, функция smooth, обмен через JSON",
    "processing.band_detection": "отдельный процесс, функция detect, обмен через JSON",
    "processing.transform": "доверенный ZIP, преобразование в сценарии или по запросу с разрешением",
    "processing.peak_shape": "вычисление профиля в приложении, для подгонки в оболочке нужен peak_shape",
    **dict.fromkeys(search.STAGES, "доверенный локальный модуль Python, регистрация через PluginRegistry"),
    "analysis.match": "отдельный процесс, расчёт оценки по запросу JSON",
    "analysis.gain": "доверенный ZIP, сценарий или предпросмотр с разрешением, штатный Gain сохраняется",
    "analysis.deconvolution": "доверенный ZIP, ручной предпросмотр с разрешением, штатная подгонка сохраняется",
    "analysis.quantification": "доверенный ZIP, ручной предпросмотр с разрешением",
    "analysis.custom": "отдельный процесс, обмен именованными результатами через JSON",
    "ui.action": "доверенный ZIP, зарегистрируйте ActionBinding с описанием и обработчиком",
    "ui.panel": "доверенный ZIP, интерфейс строит приложение по описанию панели",
    "ui.menu": "доверенный ZIP, расположение команд по их идентификаторам",
    "ui.plot_layer": "доверенный ZIP, дополнительный слой на графике",
    "ui.workspace": "доверенный ZIP, размещение поддерживаемых представлений",
    "ui.frontend": "отдельный пакет Python с точкой входа raman_phase_finder.frontend.v1",
    "export.format": "доверенный ZIP, перезапуск, приложение записывает возвращённые байты с предложенным именем",
    "workflow.pipeline": "доверенный ZIP или файл сценария, типизированные связи, запуск вручную",
}

# One ordered index for both desktops and the exported table of contents.
AREAS = MappingProxyType({
    "language": ("Interface language", "Язык интерфейса"),
    "ui": ("Shell and interface", "Оболочка и интерфейс"),
    "match": ("Phase identification and databases", "Поиск фаз и базы данных"),
    "signal": ("Spectrum processing", "Обработка спектров"),
    "science": ("Spectrum analysis", "Анализ спектров"),
    "data": ("Data import and export", "Импорт и экспорт данных"),
    "plots": ("Visualization and maps", "Визуализация и карты"),
    "custom": ("Scientific calculations and models", "Научные расчёты и модели"),
    "workflow": ("Automation and workflows", "Автоматизация и рабочие процессы"),
})
PLUGIN_AUTHOR_SDK_PROFILES = MappingProxyType({**{k: v[0] for k, v in AREAS.items()}, "full": "All sections"})
_PROFILE_SLOTS = {
    "language": set(),
    "ui": {"ui.action", "ui.panel", "ui.menu", "ui.workspace", "ui.frontend"},
    "match": {*search.STAGES, "analysis.match", "analysis.gain", "data.reference_source", "data.reference_codec"},
    "signal": {"processing.baseline", "processing.smoothing", "processing.transform", "processing.band_detection"},
    "science": {"processing.band_detection", "processing.peak_shape", "analysis.deconvolution", "analysis.quantification"},
    "data": {"data.importer", "data.reference_source", "data.reference_codec", "export.format"},
    "plots": {"ui.plot_layer", "ui.workspace", "ui.action", "ui.panel"},
    "custom": {"analysis.custom", "ui.action"},
    "workflow": {"workflow.pipeline", "ui.action"},
}


def selected_areas(profile):
    requested = {profile} if isinstance(profile, str) else set(profile)
    if "frontend" in requested:  # Older callers requested the desktop by this name.
        requested.remove("frontend")
        requested.add("ui")
    if not requested or requested.difference(PLUGIN_AUTHOR_SDK_PROFILES):
        raise ValueError("Invalid SDK selection")
    return tuple(k for k in AREAS if k in requested or "full" in requested)


def sdk_filename(areas):
    keys = selected_areas(areas)
    suffix = "" if len(keys) == len(AREAS) else "-" + "-".join(keys)
    return "Raman-Plugin-SDK" + suffix + ".txt"


def _describe(cls: type, ru: bool) -> list[str]:
    module = cls.__module__.removeprefix("vibrational_finder.plugin_api.")
    if is_dataclass(cls):
        constructors = [f"{cls.__name__}{signature(cls)}"]
        constructors.extend(("Только чтение " if ru else "read-only ") + f"{f.name}: {f.type}" for f in fields(cls) if not f.init and not f.name.startswith("_"))
    elif issubclass(cls, Enum):
        constructors = [cls.__name__ + (" — значения: " if ru else " values: ") + ", ".join(repr(item.value) for item in cls)]
    else:
        constructors = [cls.__name__ + (" — протокол" if ru else " protocol:")]
        constructors.extend(f"  {name}{signature(member.fget)}" for name, member in vars(cls).items()
                            if isinstance(member, property) and member.fget and not name.startswith("_"))
        constructors.extend(f"  def {name}{signature(member)}" for name, member in vars(cls).items()
                            if isfunction(member) and (not name.startswith("_") or name == "__call__"))
    return [f"[plugin_api.{module}]", *constructors]


def _typed_reference(slot_ids: set[str], ru: bool) -> str:
    known = {
        name: obj for module in _SDK_MODULES for name, obj in vars(module).items()
        if not name.startswith("_") and isinstance(obj, type)
        and obj.__module__.startswith("vibrational_finder.plugin_api.")
    }
    queue = [spec.interface for spec in SLOT_CONTRACTS.values()
             if spec.id in slot_ids]
    if ui.UI_ACTION_SLOT in slot_ids:
        queue.extend((
            ui.ActionBinding, ui.ResumableActionHandler, ui.OpenPanel, ui.ShowArtifact,
            ui.ShowPlotLayer, runtime.RuntimeInvoke, data_access.DataAccess, common.ComputeContext,
            artifacts.SpectrumResult, artifacts.BandsResult, artifacts.ScalarResult, artifacts.TableResult,
            artifacts.ReferenceSetResult, artifacts.AcceptedPhasesResult,
        ))
    seen = set()
    lines = ["ТИПЫ PYTHON SDK (сигнатуры конструкторов, отдельно от формата JSON)" if ru else "PYTHON SDK TYPE REFERENCE (constructor signatures; not worker JSON)"]
    for cls in queue:
        if cls in seen:
            continue
        seen.add(cls)
        description = _describe(cls, ru)
        lines.extend(("", *description))
        names = dict.fromkeys(re.findall(r"\b[A-Z][A-Za-z0-9_]*\b", "\n".join(description[1:])))
        queue.extend(known[name] for name in names if name in known and known[name] not in seen)
    return "\n".join(lines)


_CATALOG_RU = {
    "Smoothness log10(lambda)": "Гладкость log10(lambda)",
    "Omit to select automatic arPLS smoothness.": "Для автоматического выбора гладкости arPLS пропустите параметр.",
    "Moving average": "Скользящее среднее",
    "Gaussian smoothing": "Гауссово сглаживание",
    "Built-in band detection": "Встроенное определение полос",
    "Built-in Match": "Встроенный метод Match",
    "Built-in Gain": "Встроенный метод Gain",
    "Normalize to maximum (0–1)": "Нормировка по максимуму (0–1)",
    "Explicitly accepted line-only references with shifts in cm⁻¹.": "Подтверждённые эталоны со списками линий в см⁻¹.",
    "Measured bands and their axis units.": "Измеренные полосы и единицы осей.",
    "Ordered reference cards with unshifted lines in cm⁻¹, without profiles.": "Упорядоченные карточки эталонов с исходными линиями в см⁻¹ без профилей.",
    "Paired Raman spectrum coordinates. Raman checks equal array lengths separately.": "Парные координаты спектра КР. Raman отдельно проверяет равенство длин массивов.",
    "Typed columns and rows. Raman checks each row against its columns and limits total cells.": "Типизированные столбцы и строки. Raman проверяет соответствие ячеек столбцам и ограничивает общее число ячеек.",
}


def _localize_catalog(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"title", "label", "description"} and isinstance(child, str):
                value[key] = _CATALOG_RU.get(child, child)
            else:
                _localize_catalog(child)
    elif isinstance(value, list):
        for child in value:
            _localize_catalog(child)


def _topics(areas, slots):
    # Dependencies are merged before rendering. Shared content always has one owner.
    yield from ("common", "architecture", "storage")
    if "language" in areas:
        yield "language"
    if slots:
        yield "trusted"
    if slots & {"data.importer", "data.reference_source"}:
        yield "data"
    if slots & {"analysis.gain", "processing.transform", "analysis.quantification"}:
        yield "science"
    if slots & {"processing.peak_shape", "data.reference_source"}:
        yield "legacy"
    if "ui.action" in slots:
        yield from ("ui", "access")
    if "custom" in areas:
        yield "remote"
    if "workflow" in areas:
        yield "workflow"
    if "ui" in areas:
        yield "frontend"
    if areas & {"ui", "plots"}:
        yield "maps"
    if "ui" in areas:
        yield "controls"
    if areas & {"ui", "language", "plots"}:
        yield "help"
    if areas & {"match", "custom", "science", "signal"}:
        yield "workers"
        if areas & {"signal", "science"}:
            yield from ("signal", "example")
        else:
            yield "wire"
        if "match" in areas:
            yield from ("score", "linear")
        if "custom" in areas:
            yield "custom"


def _guide(ru):
    files = ("ru",) if ru else ("guide", "worker-guide")
    sections = {}
    for name in files:
        text = (_RESOURCES / f"plugin-author-{name}.txt").read_text(encoding="utf-8")
        for topic in re.split(r"^@@ ", text, flags=re.MULTILINE)[1:]:
            key, body = topic.split("\n", 1)
            if key in sections:
                raise ValueError(key)
            sections[key] = body.strip()
    return sections


def render_plugin_author_sdk(profile="full", *, language="en") -> str:
    """Export a stable union of areas, independent of selection order."""
    if language not in {"en", "ru"}:
        raise ValueError("Invalid SDK language")
    ru = language == "ru"
    areas = selected_areas(profile)
    slots = set().union(*(_PROFILE_SLOTS[k] for k in areas))
    guide = _guide(ru)
    title = "Руководство разработчика плагинов" if ru else "Plugin Author SDK"
    version = "Версия API плагинов" if ru else "Plugin API"
    parts = [f"Raman Phase Finder {APP_VERSION} — {title}\n{version} {API_VERSION} · TXT 1",
             "\n".join(f"{i}. {label[ru]}" for i, (k, label) in enumerate(AREAS.items(), 1) if k in areas)]
    parts.extend(guide[key] for key in _topics(set(areas), slots))
    if slots:
        routes = _ROUTES_RU if ru else _ROUTES
        lines = ["КОНТРАКТЫ И СПОСОБЫ ПОДКЛЮЧЕНИЯ" if ru else "SUPPORTED ROUTES AND DECLARED SLOT CONTRACTS"]
        for spec in SLOT_CONTRACTS.values():
            if spec.id in slots:
                lines.append(f"{spec.id} (v{spec.version}) — {routes[spec.id]} [{spec.interface.__name__}]")
        parts.extend(("\n".join(lines), guide["aliases"], _typed_reference(slots, ru)))
    if "match" in areas:
        parts.append("""ЗАМЕНА ЭТАПОВ ПОИСКА
Только для доверенного кода в процессе приложения. Обычный ZIP с обработчиком JSON не даёт этих прав.
Для ZIP укажите в plugin.json runtime=trusted_python, activation=restart, permissions=["runtime.python.trusted"].
В contributions укажите slot и id из примера. В files запишите SHA-256 файла payload/__init__.py с кодом ниже.
После проверки кода разрешите запуск этой версии и перезапустите приложение.
Допускается один поставщик на этап. Входные объекты меняйте только в собственной копии.
Детектор работает для автоматического Match. Подтверждённые полосы и порог 3σ сохраняются.
При одной закреплённой фазе верните до десяти ключей в порядке убывания приоритета.
Первые пять дополняют основной список, остальные идут после него. Повторяющиеся ключи удаляются.
Подгонка возвращает признаки GainFeatures. Проверка возвращает логическое значение. Чем больше оценка, тем выше позиция.
Полный поисковый модуль заменяет все этапы. Соблюдайте фильтры запроса и исключайте закреплённые карточки.""" if ru else
                     """SEARCH STAGES
Trusted in-process code only. JSON worker ZIPs do not grant this access.
In plugin.json set runtime=trusted_python, activation=restart, permissions=["runtime.python.trusted"].
Declare the slot and id in contributions. Pin the SHA-256 of payload/__init__.py in files.
Review the implementation before granting trust to this build. Restart to activate.
One provider per stage. Treat inputs as read-only. Detection applies to automatic Match only.
Confirmed bands and the 3σ gate remain in force. With one accepted phase return up to ten distinct
keys in descending priority. The first five supplement the primary list. Others follow it.
The fitter returns GainFeatures, validation returns a boolean, and higher scores rank first.
A complete engine replaces all stages. Respect query filters and exclude accepted records.""")
        parts.append("""from vibrational_finder.plugins import Plugin, Contribution

class LocalRank:
    def score(self, features):
        return features.local

PLUGIN = Plugin("example-localrank", "1.0.0", (
    Contribution("search.ranker", "localrank", "Gain", LocalRank()),
))""")
    if "workflow" in areas:
        catalog = build_method_catalog(builtin_method_descriptors())
        if ru:
            _localize_catalog(catalog)
        heading = "КАТАЛОГ ВСТРОЕННЫХ МЕТОДОВ (JSON)" if ru else "STOCK METHOD CATALOG (JSON)"
        parts.extend((guide["catalog"], heading + "\n" + json.dumps(
            catalog, allow_nan=False, ensure_ascii=False, separators=(",", ":"))))
    return "\n\n".join(parts) + "\n"
