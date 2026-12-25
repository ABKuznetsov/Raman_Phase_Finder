"""One offline help and training contract. Neither GUI is imported here."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from vibrational_finder.component_store import atomic
from vibrational_finder.core.app_paths import app_data_root
from .commands import Command
from .language import tr
from .learning_catalog import CHAPTERS, STEPS

HELP_PAGES = {
    Command.DATABASE_GUIDE: "databases",
    Command.EXPLAIN_RESULT: "result",
    Command.SHOW_HELP: "manual", Command.LEARN_FINDER: "learn",
    Command.QUICK_HELP: "quick", Command.DEMO: "demo", Command.OFFLINE_HELP: "offline",
}
INTERVAL_MS = 600
WELCOME = "Help → Learn Finder offers guided exercises and a demo with sample data."
DEMO_LABEL = "Training copy · temporary data"
DEMO_BUTTON = "No data? Try a demo"
ROUTES = {
    "full": ("Complete workflow", tuple(CHAPTERS)),
    "overview": ("Quick tour", ("overview",)),
    "identify": ("Phase identification", ("search", "phases")),
    "library": ("Find and create references", ("library", "author")),
    "process": ("Prepare a spectrum", ("process",)),
    "instrument": ("Set up an instrument", ("instrument",)),
    "bands": ("Find and inspect bands", ("bands",)),
    "compare": ("Compare samples", ("compare",)),
    "figure": ("Prepare and export a figure", ("figure",)),
    "project": ("Organize and save a project", ("project", "finish")),
}
COLUMNS = ("source", "formula", "compound", "reference_laser", "score", "gain")
ALIASES = {
    "tree": "active", "database": "sources", "mode": "overlay", "peak_editor": "detect",
    "match_settings": "search_options", "formula": "candidates", "compound": "preview",
    "background": "baseline", "calibration": "calibrate", "more": "layout", "result": "score",
}
ELEMENTS = {"elements", "query", "find", "clear", "accepted"}
PROCESSING = {"processing", "smooth", "baseline", "crop", "despike", "peak_editor"}


def demo_mode():
    return os.environ.get("RAMAN_LEARNING_DEMO") == "1"


def article(key):
    step = STEPS.get(key, STEPS.get(ALIASES.get(key), STEPS["workspace"]))
    return tr(step.title), "\n\n".join(
        tr(heading) + "\n" + tr(text) for heading, text in (
            ("What", step.detail), ("Why", CHAPTERS[step.chapter].why), ("How to use", step.task)
        )
    )


def plugin_article(descriptor):
    from vibrational_finder.plugin_api.ui import HelpTopic
    from .language import current_language
    for locale in dict.fromkeys((current_language(), "en", "ru")):
        topic = getattr(descriptor, "help_" + locale, None)
        if isinstance(topic, HelpTopic):
            title = topic.title or getattr(descriptor, "label", "") or getattr(descriptor, "title", "") or descriptor.id
            return title, "\n\n".join(tr(heading) + "\n" + text for heading, text in
                                     zip(("What", "Why", "How to use"), (topic.what, topic.why, topic.how)))


def plugin_pages(catalog):
    items = {}
    for descriptor in (*catalog.panels, *catalog.workspaces,
                       *(a.descriptor for a in catalog.actions)):
        if (topic := plugin_article(descriptor)) is not None:
            title, text = topic
            items[type(descriptor), descriptor.id] = (tr("Plugins") + " · " + title, descriptor.id + "\n\n" + text)
    return list(items.values())


def pages(page, catalog=None):
    if page == "quick":
        return tr("Quick reference"), [(tr(STEPS[key].title), article(key)[1]) for key in
                                       ("help", "import", "active", "fit", "match", "accept", "gain", "save", "shortcuts")]
    if page == "offline":
        return tr("Security and offline use"), [
            (tr("Local work"), tr("The guide runs offline. Training progress stays in settings/learning-progress.json. "
                                 "Exercises in a real project change that project. The demo has its own temporary library, "
                                 "instrument and project. Files you explicitly save elsewhere are kept.")),
            (tr("External services"), tr("Updates, online databases and package downloads may require a connection. "
                                         "Only grant permissions to trusted plugins. The AI card workflow uses a file "
                                         "or pasted text. Check the article's sharing terms before sending it to another service.")),
        ]
    return tr("Manual"), [
        (tr(ch.title), "\n\n".join([tr(ch.why)] + [
            tr(s.title) + "\n" + tr(s.detail) + "\n" + tr(s.task)
            for s in STEPS.values() if s.chapter == ch.id
        ])) for ch in CHAPTERS.values()
    ] + (plugin_pages(catalog) if catalog is not None else [])


@dataclass(frozen=True)
class Facts:
    sample: str = ""
    flags: frozenset[str] = frozenset()

    def has(self, name):
        return bool(self.sample) if name == "sample" else name in self.flags


def facts(sample, *, sources=(), tab="", **values):
    flags = {key for key, value in values.items() if value}
    if tab:
        flags.add(tab)
    for source in sources:
        if source.status == "ready" and source.count != 0:
            flags.add("library")
            if source.id == "user":
                flags.add("user_library")
    return Facts(sample or "", frozenset(flags))


def scores(rows):
    """Use actual table data, independent of the formatting of inactive cells."""
    for row in rows:
        if row.gain_score is not None:
            return False, True
        if row.cells[4] is not None:
            return True, False
    return False, False


class Coach:
    """Shared presenter. The shell reads controls, paints marks and displays plain text."""

    def __init__(self, view):
        self.view = view
        self.explain = False
        self.sources = ()
        self.preset = False
        self.next_scan = 0.
        self.guide = Guide(self.read(refresh=True))

    def read(self, refresh=False):
        if refresh or self.guide.step.check in ("library", "user_library", "preset"):
            from vibrational_finder.instruments import Instruments
            from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog
            if refresh or self.guide.step.check == "preset":
                self.preset = bool(Instruments().items)
            if refresh or self.guide.step.check != "preset" and monotonic() >= self.next_scan:
                self.sources = LocalReferenceCatalog().sources()
                self.next_scan = monotonic() + 3.
        return self.view.read_state(self.sources, self.preset)

    def select(self, index):
        self.explain = False
        self.guide.select(tuple(ROUTES)[index], self.read(refresh=True))
        self.refresh()

    def refresh(self):
        guide = self.guide
        state = self.read()
        step = guide.step
        self.view.render(guide.header(state), tr(step.title), tr(step.task),
                         article(step.id)[1] if self.explain else "",
                         tr(guide.error) if guide.error else guide.status(state), buttons(guide))
        if not guide.paused:
            self.view.mark(step.target, False)
        else:
            self.view.unmark()

    def act(self, action):
        if action == "show":
            self.view.mark(self.guide.step.target, True)
        elif action == "explain":
            self.explain = not self.explain
        elif action == "check":
            self.next_scan = 0.
        elif action != "check":
            if self.guide.move(action, self.read()):
                self.view.finish()
                return
            self.explain = False
        self.refresh()

    def tick(self):
        if not self.guide.paused:
            self.refresh()


def route_steps(route, state):
    chapters = ROUTES[route][1]
    steps = [s.id for s in STEPS.values() if s.chapter in chapters]
    if state.sample:
        steps = [key for key in steps if key != "import"]
    elif route not in ("overview", "library") and "import" not in steps:
        steps.insert(0, "import")
    if "match" in steps and "library" not in steps and not state.has("library"):
        i = steps.index("elements")
        steps[i:i] = ["sources", "library"]
    return steps


class Guide:
    """Explicit navigation only. State checks never claim a scientific result is correct."""

    def __init__(self, state, path: Path | None = None):
        self.path = path or app_data_root() / "settings" / "learning-progress.json"
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        route = data.get("route")
        self.route = route if isinstance(route, str) and route in ROUTES else "full"
        saved = data.get("steps")
        self.progress = {key: val for key, val in saved.items()
                         if key in ROUTES and isinstance(val, str)} if isinstance(saved, dict) else {}
        self.paused = data.get("paused") is True
        self.error = ""
        self.select(self.route, state, initial=True)

    def select(self, route, state, initial=False):
        self.route = route
        self.steps = route_steps(route, state)
        current = self.progress.get(route)
        self.index = self.steps.index(current) if current in self.steps else 0
        if current == "import" and state.sample:
            plain = route_steps(route, Facts(flags=state.flags))
            self.index = min(plain.index("import"), len(self.steps)-1) if "import" in plain else 0
        if current in ("sources", "library") and current not in self.steps and "elements" in self.steps:
            self.index = self.steps.index("elements")
        if not state.sample and "import" in self.steps:
            self.index = min(self.index, self.steps.index("import"))
        if "match" in self.steps and not state.has("library"):
            self.index = min(self.index, self.steps.index("sources"))
        if not initial:
            self.paused = False
            self.save()

    @property
    def step(self):
        return STEPS[self.steps[self.index]]

    @property
    def last(self):
        return self.index == len(self.steps) - 1

    def status(self, state):
        if self.paused:
            return tr("Paused")
        if not self.step.check:
            return tr("Review this step yourself, then choose Next.")
        if state.has(self.step.check):
            return tr("Step verified. Choose Next.")
        return tr("Waiting for the action. You can skip this step.")

    def header(self, state):
        return (f"{self.index+1}/{len(self.steps)} · {tr(CHAPTERS[self.step.chapter].title)}\n"
                + tr("Sample") + " · " + (state.sample or tr("No spectrum")))

    def move(self, action, state):
        if action == "pause":
            self.paused = not self.paused
        elif self.paused:
            return False
        elif action == "previous":
            self.index = max(0, self.index-1)
        elif action in ("skip", "next"):
            if action == "next" and self.step.check and not state.has(self.step.check):
                return False
            if self.last:
                self.progress.pop(self.route, None)
                self.save(complete=True)
                return True
            self.index += 1
        else:
            return False
        self.save()
        return False

    def save(self, complete=False):
        if not complete:
            self.progress[self.route] = self.step.id
        try:
            atomic(self.path, json.dumps(dict(route=self.route, steps=self.progress, paused=self.paused)).encode())
            self.error = ""
        except OSError:
            self.error = "Could not save training progress."


ACTIONS = ("show", "explain", "check", "previous", "next", "skip", "pause")
LABELS = dict(zip(ACTIONS, ("Show me", "Explanation", "Check step", "Previous", "Next", "Skip", "Pause")))


def buttons(guide):
    labels = dict(LABELS)
    if guide.paused:
        labels["pause"] = "Resume"
    if guide.last:
        labels["next"] = "Finish"
    return [(action, tr(label), action == "pause" or not guide.paused and
             (action != "previous" or guide.index > 0)) for action, label in labels.items()]
