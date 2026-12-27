"""Shared prompts for native project tree dialogs."""

from vibrational_finder.interface_model.language import tr


NOTE_TITLES = {"project": "Project notes", "series": "Series notes", "spectrum": "Spectrum notes"}


def delete_tree_prompt(kind: str, name: str) -> tuple[str, str]:
    detail = ("Its spectra will remain under No series." if kind == "series"
              else "This removes the spectrum and its project metadata.")
    return tr("Delete project item"), tr("Delete '{label}'?").format(label=name) + "\n\n" + tr(detail)


class MeasurementTree:
    """Resolve memberships once in project order, including incomplete imported series."""

    def __init__(self, ids, groups):
        self.ids = tuple(dict.fromkeys(ids))
        self.parents = {}
        self.members = {}
        known = set(self.ids)
        for group, members in groups:
            assigned = []
            for key in members:
                if key in known and key not in self.parents:
                    self.parents[key] = group
                    assigned.append(key)
            self.members[group] = tuple(assigned)

    def labels(self, checked, names):
        from vibrational_finder.interface_model.label_input import spectrum_caption
        number = 0
        for key in self.ids:
            visible = key in checked
            number += visible
            yield key, spectrum_caption(number if visible else 0, names[key] or "Spectrum")

    def counts(self, group, checked):
        members = self.members[group]
        return sum(key in checked for key in members), len(members)

    def series_row(self, group, name, checked):
        count, total = self.counts(group, checked)
        return f"{name}  ({count}/{total})", (0 if not count else 1 if count == total else 2)


def frontend_tree(view):
    groups = view.workspace.series if view.workspace else ()
    return MeasurementTree((n.target.id for n in view.project_tree if n.target.kind == "spectrum"),
                           ((g.id, g.members) for g in groups))


def matching_rows(rows, query, after=None):
    """Match original names, ignoring numbering, note markers and series counters."""
    term = query.strip().casefold()
    matches = [key for key, name in rows if term in name.casefold()]
    if after in matches:
        pos = matches.index(after) + 1
        return matches[pos:] + matches[:pos]
    return matches
