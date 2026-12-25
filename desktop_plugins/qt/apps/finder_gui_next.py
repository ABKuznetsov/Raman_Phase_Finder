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


def _show_plugin_loading(window, session):
    """Drain immutable progress events on the UI thread, after the first paint."""
    from concurrent.futures import ThreadPoolExecutor
    from queue import Empty, SimpleQueue
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QVBoxLayout
    from vibrational_finder.plugins.loading import loading_title

    dialog = QDialog(window)
    dialog.setWindowTitle(loading_title())
    dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    dialog.setFixedWidth(460)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.addWidget(QLabel(loading_title()))
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    layout.addWidget(label)
    bar = QProgressBar()
    bar.setRange(0, 0)
    layout.addWidget(bar)
    events = SimpleQueue()
    timer = QTimer(dialog)
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="raman-plugins")
    future = executor.submit(run_core_task, lambda: session.load_pending(events.put))

    def poll():
        done = future.done()
        while True:
            try:
                event = events.get_nowait()
            except Empty:
                break
            label.setText(event.line)
            if event.total > 1:
                bar.setRange(0, event.total)
                bar.setValue(event.completed)
        if not done:
            return
        timer.stop()
        try:
            session.publish(future.result())
            window._refresh_plugin_tools()
            window._refresh_analysis_preview_permissions()
            window._refresh_project_plugin_notice()
            if session.issues:
                window.statusBar().showMessage(" · ".join(
                    f"{issue.plugin_id} — {issue.message}" for issue in session.issues), 10000)
        except (Exception, SystemExit) as exc:
            window.statusBar().showMessage(f"{loading_title()} — {exc}", 10000)
        finally:
            executor.shutdown(wait=False)
            dialog.accept()
            dialog.deleteLater()

    timer.timeout.connect(poll)
    timer.start(40)
    dialog.open()
    return dialog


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
    from vibrational_finder.core.app_paths import host_root
    from vibrational_finder.plugins import prepare_desktop_plugins
    session = prepare_desktop_plugins()
    icon_path = host_root() / "icon.png"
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
    window.show()
    app.processEvents()
    handshake.mark_ready()
    progress = _show_plugin_loading(window, session) if session.pending else None
    if args.smoke_test:
        if progress is not None:
            from PySide6.QtCore import QEventLoop, QTimer
            loop = QEventLoop()
            timeout = QTimer(progress)
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            progress.finished.connect(loop.quit)
            timeout.start(60000)
            loop.exec()
        window.hide()
        window.close()
        app.processEvents()
        return int(bool(session.pending))
    from vibrational_finder.interface_model.learning import WELCOME, demo_mode
    from vibrational_finder.interface_model.language import tr
    if demo_mode():
        from PySide6.QtCore import QTimer
        QTimer.singleShot(500, lambda: window._context_help.open("learn"))
    else:
        from PySide6.QtCore import QTimer
        from vibrational_finder.ui.learning_help import offer_databases
        if not projects:
            window.statusBar().showMessage(tr(WELCOME), 12000)
        offer = QTimer(window)
        offer.setSingleShot(True)
        offer.timeout.connect(lambda: offer_databases(window))
        if progress is not None:
            progress.finished.connect(lambda _result: offer.start(400))
        else:
            offer.start(400)
    if not demo_mode() and os.environ.get("IR_RAMAN_CHECK_UPDATES") == "1":
        from vibrational_finder.ui.deferred_updates import update_controller

        update_controller(window).schedule()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
