"""Frontend-independent creation and review of a Raman sample card."""
from __future__ import annotations

from math import ceil
from json import JSONDecodeError, dumps
from pathlib import Path
import re

from vibrational_finder.services.reference_card_io import (
    CARD_FORMAT, CARD_VERSION, is_raman_shift_unit, parse_card_json, validate_reference_card, write_json_atomic,
)
from .reference_authoring import BAND, CARD, SOURCE, ReferenceCardDraft, _parse

METHODS = (
    ("manual", "Enter manually", "Describe the sample and the measurement. Add vibration bands, an experimental spectrum or both.", "Start manually"),
    ("ai", "Fill from an article with AI", "Use your own AI service and a paper. Import its answer and check each step against the article.", "Start with AI"),
)
INSTRUCTIONS = (
    "Save the template as JSON or TXT. Both files contain the same JSON fields.",
    "Attach the template and the article to your AI chat. Send the request below.",
    "Save the reply as JSON or TXT, or copy it. On the next screen you can open the file or paste the reply.",
)
PROMPT = (
    "Fill in the attached Raman template for one sample using only the article. "
    "Keep the JSON keys, units and source IDs. Give the citation and DOI if available. "
    "Use one band per reported Raman shift in cm⁻¹. Include the page, table or figure in comment. "
    "Use null for unknown values and [] for missing bands. Do not invent intensities or digitize plots. "
    "Leave profiles empty. Return only the completed JSON object."
)
STEPS = ("sample", "conditions", "bands", "profiles", "review")
PAGES = {
    "choice": ("Create a sample card", "Choose how to prepare the reference for your library."),
    "instructions": ("Prepare the article and template", "You need access to an AI chat and the article. Raman does not send any files."),
    "answer": ("Import the AI reply", "Open a completed template or paste JSON below. You can edit it before reviewing the card."),
    "sample": ("Sample details", "Enter at least a name or a formula. Include sample identifiers and composition in the notes."),
    "conditions": ("Sources and acquisition", "Add a publication or a measurement and check the acquisition conditions. Leave unknown fields empty."),
    "bands": ("Vibrational bands", "Check shifts, intensities, modes and assignments. You can skip this step if you have a spectrum."),
    "profiles": ("Experimental spectrum", "Attach one or more measurements. Check the axis units and source for each. A spectrum is optional if bands are present."),
    "review": ("Review the sample card", "Check the plot and the details. Go back to make corrections or save to your personal library."),
}
_SAMPLE = {"name", "formula", "alternative_name", "notes", "sample_form"}
FIELDS = {
    "sample": tuple(f for f in CARD if f.key in _SAMPLE),
    "conditions": tuple(f for f in CARD if f.key not in _SAMPLE),
}
_MAX_REPLY = 32 * 1024 * 1024


def guide_error(exc, tr):
    message = str(exc)
    if match := re.fullmatch(r"Invalid JSON at line (\d+), column (\d+)\.", message):
        return tr("Invalid JSON at line {line}, column {column}.").format(line=match[1], column=match[2])
    if match := re.fullmatch(r"Band (\d+): (\w+) must be a finite number\.", message):
        return tr("Band {number} needs a numeric {field}.").format(number=match[1], field=match[2])
    if match := re.fullmatch(r"(.+): enter a (?:valid )?finite number\.", message):
        return tr("Check the numeric value for {field}.").format(field=tr(match[1]))
    if "unknown source " in message or "source_ids must be" in message:
        return tr("Check that source_ids refers to IDs in sources.")
    if "unknown profile " in message:
        return tr("Check the profile_id of each band or set it to null.")
    if message.startswith("Profile ") and "must contain" in message:
        return tr("Provide paired x and y arrays for each spectrum or leave profiles empty.")
    return tr(message)


def ai_template():
    def blank(fields):
        return {f.key: None for f in fields if f.key != "source_ids"}

    return {
        "format": CARD_FORMAT, "version": CARD_VERSION, "kind": "raman",
        "metadata": blank(CARD),
        "sources": [{"id": "source-1", **blank(SOURCE), "type": "literature"}],
        "source_ids": ["source-1"], "profiles": [],
        "bands": [{**blank(BAND), "source_ids": ["source-1"]}],
    }


def save_template(path):
    path = Path(path)
    if path.suffix.lower() not in (".json", ".txt"):
        raise ValueError("Choose a JSON or TXT file.")
    write_json_atomic(path, ai_template())


def read_reply(path):
    with Path(path).open("rb") as stream:
        data = stream.read(_MAX_REPLY + 1)
    if len(data) > _MAX_REPLY:
        raise ValueError("Reference JSON exceeds the file size limit.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Open a JSON or TXT file encoded in UTF-8.") from None


def parse_reply(text):
    """Accept a single JSON object from an external chat, never executable input."""
    text = text.strip().lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Open a file or paste the AI reply.")
    fenced = re.fullmatch(r"\x60{3}(?:json|txt)?\s*(.*?)\s*\x60{3}", text, re.I | re.S)
    if fenced:
        text = fenced[1]
    try:
        doc = parse_card_json(text.encode("utf-8"))
        # JSON allows isolated surrogate escapes that native text fields cannot display.
        if "\\u" in text:
            dumps(doc, ensure_ascii=False).encode("utf-8")
    except JSONDecodeError as exc:
        raise ValueError("Invalid JSON at line {line}, column {column}.".format(line=exc.lineno, column=exc.colno)) from None
    except (UnicodeError, RecursionError):
        raise ValueError("Invalid JSON in the AI reply.") from None
    if (not isinstance(doc, dict) or doc.get("format") != CARD_FORMAT or doc.get("version") != CARD_VERSION
            or str(doc.get("kind", "")).lower() != "raman" or not isinstance(doc.get("metadata"), dict)):
        raise ValueError("Use the completed Raman JSON template for one sample.")
    if set(doc) - {"format", "version", "kind", "metadata", "sources", "source_ids", "profiles", "bands"}:
        raise ValueError("Unexpected fields in the reply. Keep the template keys.")
    meta = doc["metadata"]
    bands = doc.get("bands")
    if isinstance(bands, list):
        # Skip only the untouched example row, never a mode with a missing shift.
        doc["bands"] = [b for b in bands if not isinstance(b, dict) or
                        any(v not in (None, "") for k, v in b.items() if k != "source_ids")]
    validate_reference_card(doc, draft=True)
    for fields, rows in ((CARD, [meta]), (BAND, doc.get("bands") or []), (SOURCE, doc.get("sources") or [])):
        for row in rows:
            for field in fields:
                value = row.get(field.key)
                if value is None or field.kind == "sources":
                    continue
                if isinstance(value, (list, dict, bool)):
                    raise ValueError("Use text or numbers for the template fields.")
                if field.kind in ("positive", "nonnegative", "number", "required number"):
                    row[field.key] = _parse(field, str(value))
                elif field.kind in ("text", "multiline"):
                    row[field.key] = str(value)
    if not doc.get("profiles") and not doc.get("bands") and not any(str(v or "").strip() for v in meta.values()):
        raise ValueError("The template is empty. Load the completed reply.")
    return ReferenceCardDraft(payload=doc)


class ReferenceGuide:
    """Retain unfinished manual and AI work independently until explicit save."""

    def __init__(self, draft):
        if draft.target:
            raise ValueError("This guide creates new cards only.")
        self._drafts = {"manual": draft}
        self._inputs = {"manual": {}}
        self.method = "manual"
        self.page = "choice"
        self._loaded = None
        self.preview = None
        # A supplied result already has a spectrum or a line list. Show it
        # for review before saving, with all earlier steps available via Back.
        if draft.rows("bands") or draft.rows("profiles"):
            self.preview = CardPreview(draft.payload())
            self.page = "review"

    @property
    def draft(self):
        return self._drafts.get(self.method)

    @property
    def fields(self):
        return FIELDS.get(self.page, ())

    @property
    def values(self):
        return {**self.draft.values("card"), **self._inputs[self.method]}

    @property
    def next_label(self):
        return {"instructions": "Go to reply", "answer": "Check card", "profiles": "Preview card",
                "review": "Save to my library"}.get(self.page, "Next")

    def heading(self, tr):
        title, hint = PAGES[self.page]
        if self.page in STEPS:
            prefix = tr("Check AI data") if self.method == "ai" else tr("Sample card")
            return f"{prefix}   ·   {STEPS.index(self.page)+1} / {len(STEPS)}", tr(title), tr(hint)
        number = {"instructions": "1 / 2", "answer": "2 / 2"}.get(self.page)
        return (f"{tr('Article and AI')}   ·   {number}" if number else ""), tr(title), tr(hint)

    def choose(self, method):
        if self.page != "choice" or method not in {item[0] for item in METHODS}:
            raise ValueError("Choose how to prepare the reference for your library.")
        self.method = method
        self.page = "instructions" if method == "ai" else "sample"

    def remember(self, values):
        # Keep unfinished numbers as typed when going back or editing a source.
        pending = self._inputs[self.method]
        for field in self.fields:
            if field.key in values:
                if field.key == "source_ids":
                    self.draft.set_fields("card", None, {field.key: values[field.key]})
                else:
                    pending[field.key] = values[field.key]

    def add_source_link(self):
        ids = self.draft.values("card")["source_ids"]
        self.draft.set_fields("card", None, {"source_ids": (*ids, self.draft.rows("sources")[-1][0])})

    def back(self, values=None):
        if self.page in STEPS:
            self.remember(values or {})
            self.preview = None
            if self.page != "sample":
                self.page = STEPS[STEPS.index(self.page) - 1]
                return
        self.page = {"answer": "instructions", "sample": "answer" if self.method == "ai" else "choice"}.get(self.page, "choice")

    def replaces_reply(self, text):
        return self._loaded is not None and self._loaded != text

    def advance(self, values=None, *, reply=""):
        if self.page == "instructions":
            self.page = "answer"
        elif self.page == "answer":
            if self._loaded != reply:
                draft = parse_reply(reply)
                self._drafts["ai"] = draft
                self._inputs["ai"] = {}
                self._loaded = reply
            self.page = "sample"
        elif self.page in STEPS[:-1]:
            if self.fields:
                self.remember(values or {})
                pending = self._inputs[self.method]
                current = {f.key: pending[f.key] for f in self.fields if f.key in pending}
                self.draft.set_fields("card", None, current)
                for key in current:
                    pending.pop(key)
                card = self.draft.values("card")
                if not (card["name"].strip() or card["formula"].strip()):
                    raise ValueError("Add the phase name or formula.")
            if self.page == "profiles":
                self.preview = CardPreview(self.draft.payload())
            self.page = STEPS[STEPS.index(self.page) + 1]
        else:
            raise ValueError("Complete the card steps first.")

    def result(self):
        if self.page != "review":
            raise ValueError("Complete the card steps first.")
        return self.draft.payload()


class CardPreview:
    """One plot per trace plus a separate stick diagram, without inventing spectra."""

    def __init__(self, payload):
        self.meta = payload["metadata"]
        self.sources = payload.get("sources") or []
        self.profiles = payload.get("profiles") or []
        self.bands = payload.get("bands") or []

    def summary(self, tr):
        meta = self.meta
        form = meta.get("sample_form")
        kind = {"powder": "Powder", "crystal": "Single crystal"}.get(str(form))
        parts = (meta.get("name"), meta.get("formula"), tr(kind) if kind else form, meta.get("acquisition_mode"))
        sample = "  ·  ".join(dict.fromkeys(" ".join(str(s).split()) for s in parts if s))
        if meta.get("tensor_method") == "model":
            sample += "  ·  " + tr("Model intensities")
        laser = meta.get("laser_nm")
        source = meta.get("citation") or meta.get("doi") or next(
            (s.get("citation") or s.get("doi") or s.get("database") for s in self.sources
             if s.get("citation") or s.get("doi") or s.get("database")), "")
        counts = (f"{tr('Sources')}  {len(self.sources)}", f"{tr('Bands')}  {len(self.bands)}",
                  f"{tr('Profiles')}  {len(self.profiles)}", f"{laser} {tr('nm')}" if laser else "")
        return "\n".join(filter(None, (sample[:120], "  ·  ".join(filter(None, counts)), " ".join(str(source).split())[:120])))

    def choices(self, tr):
        labels = [f"{p['id']}  ·  {len(p['x'])} {tr('points')}" for p in self.profiles]
        if self.bands:
            labels.append(tr("Band positions"))
        return labels

    def plot(self, index, tr):
        if index < len(self.profiles):
            profile = self.profiles[index]
            unit = profile.get("x_unit")
            xlabel = tr("Raman shift, cm⁻¹") if is_raman_shift_unit(unit) else f"X · {unit or tr('Unit not specified')}"
            ylabel = tr("Intensity") + (" · " + profile["y_unit"] if profile.get("y_unit") else "")
            return Plot(profile["x"], profile["y"], xlabel, ylabel)
        numeric = all(b.get("intensity") not in (None, "") for b in self.bands)
        return Plot([b["position_cm1"] for b in self.bands],
                    [b["intensity"] for b in self.bands] if numeric else [1] * len(self.bands),
                    tr("Raman shift, cm⁻¹"), tr("Intensity") if numeric else tr("Positions only · intensities incomplete"),
                    sticks=True, numeric=numeric)


class Plot:
    def __init__(self, xs, ys, xlabel, ylabel, *, sticks=False, numeric=True):
        self.xlabel, self.ylabel, self.numeric, self.sticks = xlabel, ylabel, numeric, sticks
        # Keep extrema in acquisition order even for narrow peaks in dense spectra.
        step = 1 if sticks else max(1, ceil(len(xs) / 1100))
        points = []
        for start in range(0, len(xs), step):
            block = list(zip(map(float, xs[start:start+step]), map(float, ys[start:start+step])))
            if len(block) <= 4:
                points.extend(block)
            else:
                order = range(len(block))
                indices = {0, len(block)-1, min(order, key=lambda i: block[i][1]), max(order, key=lambda i: block[i][1])}
                points.extend(block[i] for i in sorted(indices))
        self.points = points
        self.left, self.right = min(map(float, xs)), max(map(float, xs))
        if self.left == self.right:
            delta = max(1, abs(self.left)*.01)
            self.left, self.right = self.left - delta, self.right + delta
        self.low, self.high = min(map(float, ys)), max(map(float, ys))
        if sticks:
            self.low, self.high = min(self.low, 0), max(self.high, 0)
        if self.low == self.high:
            delta = max(1, abs(self.low)*.01)
            self.low, self.high = self.low - delta, self.high + delta

    def drawing(self, width, height):
        """Pixel paths and centered labels for both native canvases."""
        x0, x1, y0, y1 = 68, max(128, width-40), 34, max(54, height-52)
        def x(value):
            return x0 + (value-self.left) / (self.right-self.left) * (x1-x0)
        def y(value):
            return y1 - (value-self.low) / (self.high-self.low) * (y1-y0)
        paths = [("#57616e", [(x0, y0), (x0, y1), (x1, y1)])]
        labels = [((x0+x1)/2, y1+37, self.xlabel), ((x0+x1)/2, 15, self.ylabel)]
        if self.numeric:
            labels.extend([(32, y0, f"{self.high:.4g}"), (32, y1, f"{self.low:.4g}")])
        for i in range(5):
            tick = self.left + (self.right-self.left)*i/4
            labels.append((x(tick), y1+15, f"{tick:.5g}"))
        if self.sticks:
            paths.extend(("#007c83", [(x(a), y(0)), (x(a), y(b))]) for a, b in self.points)
        else:
            paths.append(("#c32d50", [(x(a), y(b)) for a, b in self.points]))
        return paths, labels
