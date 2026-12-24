from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from collections.abc import Sequence

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from vibrational_finder.io.project_io import PROJECT_SUFFIXES
from vibrational_finder.apps.startup_handshake import StartupHandshake
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.io.xy_loader import load_raman_spectrum
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.metadata import APP_NAME
from vibrational_finder.project_model import append_observed_spectrum
from vibrational_finder.project_state import VibrationalProjectState
from vibrational_finder.ui.analysis_windows import SpectroscopyFinderWindow
from vibrational_finder.ui.project_file_open import ProjectFileOpenHandler


def build_local_project(spectrum_paths: Sequence[str]) -> VibrationalProjectState:
    from vibrational_finder.ui.plot_display_actions import saved_finder_plot_settings

    project = VibrationalProjectState()
    project.ui.plot_view_settings.update(saved_finder_plot_settings())
    for path in spectrum_paths:
        spectrum = run_core_task(lambda path=path: load_raman_spectrum(path))
        if not isinstance(spectrum, ObservedSpectrum):
            continue
        append_observed_spectrum(project, spectrum)
    if project.spectrum_order_ids:
        project.active_spectrum_key = project.spectrum_order_ids[0]
    return project


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("files", nargs="*", help="One .rpff or .scp project or Raman spectra to import")
    parser.add_argument("--smoke-test", action="store_true")
    args = parser.parse_args(argv)
    paths = [Path(file) for file in args.files]
    projects = [path for path in paths if path.suffix.lower() in PROJECT_SUFFIXES]
    if projects and len(paths) != 1:
        parser.error("Open one .rpff or .scp project at a time; import measurements after opening it.")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    from vibrational_finder import metadata
    icon_path = Path(metadata.__file__).resolve().parents[2] / "icon.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    file_open_handler = ProjectFileOpenHandler(app)
    try:
        project = build_local_project([] if projects else args.files)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    window = SpectroscopyFinderWindow(project, defer_source_settings=True)
    if projects and args.smoke_test:
        try:
            window.open_project_path(projects[0])
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    if projects and not args.smoke_test:
        file_open_handler.enqueue_path(projects[0])
    file_open_handler.set_window(window)
    handshake = StartupHandshake.from_environment()
    handshake.mark_prepared()
    handshake.wait_until_show(app)
    if args.smoke_test:
        window.show()
        app.processEvents()
        handshake.mark_ready()
        window.close()
        app.processEvents()
        return 0
    window.show()
    app.processEvents()
    handshake.mark_ready()
    if os.environ.get("IR_RAMAN_CHECK_UPDATES") == "1":
        from vibrational_finder.ui.deferred_updates import update_controller

        update_controller(window).schedule()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
