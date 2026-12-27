"""Shared prompts for native project tree dialogs."""

from vibrational_finder.interface_model.language import tr


NOTE_TITLES = {"project": "Project notes", "series": "Series notes", "spectrum": "Spectrum notes"}


def delete_tree_prompt(kind: str, name: str) -> tuple[str, str]:
    detail = ("Its spectra will remain under No series." if kind == "series"
              else "This removes the spectrum and its project metadata.")
    return tr("Delete project item"), tr("Delete '{label}'?").format(label=name) + "\n\n" + tr(detail)
