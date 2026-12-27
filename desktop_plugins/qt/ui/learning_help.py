"""Thin, nonmodal Qt views for the offline help contract."""
from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton, QTextBrowser, QVBoxLayout,
)
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model import learning as learn
from vibrational_finder.interface_model import database_guide as db
from vibrational_finder.interface_model.result_help import result_pages
from vibrational_finder.interface_model.plugin_presentation import plugin_catalog
from .context_help_topics import locate, read_state
from .context_help import Mark
from .language import caption, choice, watch


def reader(parent, content):
    dialog = QDialog(parent)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    layout = QVBoxLayout(dialog)
    selector = QComboBox()
    layout.addWidget(selector)
    body = QTextBrowser()
    def translate(owner):
        title, pages = content()
        owner.setWindowTitle(title)
        index = max(0, selector.currentIndex())
        with QSignalBlocker(selector):
            selector.clear()
            for name, text in pages:
                selector.addItem(name, text)
            selector.setCurrentIndex(min(index, len(pages)-1))
        body.setPlainText(selector.currentData())
    selector.currentIndexChanged.connect(lambda _: body.setPlainText(selector.currentData()))
    watch(dialog, "help-content", translate)
    layout.addWidget(body)
    close = caption(QPushButton(), "Close")
    close.clicked.connect(dialog.close)
    layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
    dialog.resize(580, 500)
    dialog.show()
    return dialog


def plugin_help(parent, layout, descriptor):
    if learn.plugin_article(descriptor):
        parent._raman_help = descriptor
        button = QPushButton("?")
        button.setFixedWidth(32)
        caption(button, "Help", "setToolTip")
        button.clicked.connect(lambda: reader(parent, lambda: (tr("Help"), [learn.plugin_article(descriptor)])))
        layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignRight)


def open_help(controller, page):
    w = controller.window
    controller.set_enabled(False)
    if page == "databases":
        DatabaseGuide(w).open()
    elif page == "learn":
        if controller.coach is None:
            controller.coach = LearningDialog(w)
        controller.coach.show()
        controller.coach.raise_()
        controller.coach.activateWindow()
    elif page == "demo":
        from vibrational_finder.apps.learning_demo import map_demo
        def show_maps():
            from .plot_display_actions import saved_finder_plot_settings
            demo = map_demo()
            demo.ui.plot_view_settings.update(saved_finder_plot_settings())
            w.apply_project_state(demo, path=None, take_ownership=True)
            w.map_tabs.show_map()
        if not w._project_file_busy():
            w._request_document_replacement("open another project", show_maps)
    elif page == "training_demo":
        from vibrational_finder.apps.learning_demo import launch_demo
        if not learn.demo_mode():
            try:
                launch_demo("qt")
            except OSError as exc:
                QMessageBox.warning(w, tr("Help"), str(exc))
    elif page == "result":
        panel = w.candidate_workspace
        index = panel.table.currentRow()
        key = panel.candidate_key_at(index) if index >= 0 else None
        sample = w.active_spectrum()
        row = panel._phase_rows.get(key)
        if row is None and key and (match := panel.result_for_key(key, align_for_gain=False)):
            from vibrational_finder.apps.frontend_phases import match_evidence
            from vibrational_finder.core.spectral_metadata import excitation_wavelength_nm
            from vibrational_finder.plugin_api.frontend import FrontendTableRow
            card = match.candidate
            row = FrontendTableRow((card.source, card.formula, card.name, excitation_wavelength_nm(card),
                                    match.score.combined, None), markers=tuple(b.position for b in match.reference_bands),
                                   evidence=match_evidence(match))
        name = sample.name if sample else ""
        reader(w, lambda: result_pages(row, name, selected=index >= 0))
    else:
        catalog = plugin_catalog(w._presentation) if page == "manual" else None
        reader(w, lambda: learn.pages(page, catalog))


def offer_databases(window):
    if (window.isVisible() and not window.source_settings_dialog.isVisible()
            and not window.findChild(DatabaseGuide) and db.should_offer()):
        DatabaseGuide(window).open()


class DatabaseGuide(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.host = window
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        caption(self, db.TITLE, "setWindowTitle")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(9)

        def label(text, heading=False):
            widget = caption(QLabel(), text)
            widget.setWordWrap(True)
            widget.setTextFormat(Qt.TextFormat.PlainText)
            if heading:
                widget.setStyleSheet("font-size: 15px; font-weight: 600;")
            layout.addWidget(widget)

        online = db.downloads_enabled()
        label(db.HEADING, True)
        label(db.INTRO if online else db.NO_NETWORK)
        self.sources = {}
        for item in db.SOURCES:
            box = caption(QCheckBox(), item.label)
            box.setChecked(item == db.SOURCES[0])
            box.setEnabled(online)
            self.sources[item.source_id] = box
            layout.addWidget(box)
        for title, text in db.SEARCH:
            layout.addSpacing(5)
            label(title, True)
            label(text)
        layout.addSpacing(7)
        self.hide_next = caption(QCheckBox(), db.HIDE)
        self.hide_next.setChecked(db.hidden())
        layout.addWidget(self.hide_next)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.manage = caption(QPushButton(), db.MANAGE)
        self.later = caption(QPushButton(), db.LATER)
        self.download = caption(QPushButton(), db.GET)
        for box in self.sources.values():
            box.toggled.connect(self._update_button)
        controller = window.source_management_job_controller
        controller.runningChanged.connect(self._update_button)
        self._update_button()
        self.later.setDefault(True)
        buttons.addWidget(self.manage)
        buttons.addStretch()
        buttons.addWidget(self.later)
        buttons.addWidget(self.download)
        self.manage.clicked.connect(lambda: self.done(2))
        self.later.clicked.connect(self.reject)
        self.download.clicked.connect(self.accept)
        self.finished.connect(self._finish)
        self.setFixedWidth(530)
        self.adjustSize()

    def _selected(self):
        return db.selected_sources(key for key, box in self.sources.items() if box.isChecked())

    def _update_button(self):
        busy = self.host.source_management_job_controller.is_running()
        self.download.setEnabled(db.downloads_enabled() and not busy and bool(self._selected()))

    def _finish(self, result):
        try:
            db.remember(self.hide_next.isChecked())
        except OSError:
            self.host.statusBar().showMessage(tr(db.SAVE_ERROR), 7000)
        if not result:
            return
        self.host._show_source_settings()
        if result != QDialog.DialogCode.Accepted or not db.downloads_enabled():
            return
        choices = self._selected()
        panel = self.host.source_settings_panel
        controller = self.host.source_management_job_controller
        if not choices or controller.is_running():
            panel.operation_status.setText(tr(db.UNAVAILABLE))
            return
        if panel.source_filter.currentIndex() != 0:
            panel.source_filter.setCurrentIndex(0)
        panel._select_source(choices[0].name, panel._visible_source_names())
        for item in choices:
            card = panel.source_action_cards.get(item.name)
            if card and item.package and (index := card.packages.findData(item.package)) >= 0:
                card.packages.setCurrentIndex(index)
        self.host._analysis_sources_changed()
        controller.start_downloads(choices)


class LearningDialog(QDialog):
    def __init__(self, window):
        super().__init__(window, Qt.WindowType.Tool)
        self.host = window
        caption(self, "Learn Finder", "setWindowTitle")
        self.highlight = Mark(window)
        self.model = learn.Coach(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 14, 15, 14)
        layout.setSpacing(9)
        self.routes = QComboBox()
        for key, (name, _) in learn.ROUTES.items():
            choice(self.routes, name, key)
        self.routes.setCurrentIndex(tuple(learn.ROUTES).index(self.model.guide.route))
        self.routes.currentIndexChanged.connect(self.model.select)
        layout.addWidget(self.routes)
        self.header, self.title, self.task, self.details, self.status = [QLabel() for _ in range(5)]
        for label in (self.header, self.title, self.task, self.details, self.status):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        self.title.setStyleSheet("font-weight: bold; font-size: 17px")
        self.status.setStyleSheet("border-left: 3px solid #a477ff; padding: 6px")
        layout.addStretch()
        actions = QGridLayout()
        layout.addLayout(actions)
        self.actions = {}
        for i, action in enumerate(learn.ACTIONS):
            button = QPushButton()
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, a=action: self.model.act(a))
            self.actions[action] = button
            actions.addWidget(button, i//3, i%3)
        if learn.demo_mode():
            actions.addWidget(caption(QLabel(), learn.DEMO_LABEL), 2, 1, 1, 2)
        else:
            demo = caption(QPushButton(), learn.DEMO_BUTTON)
            demo.clicked.connect(lambda: window._context_help.open("training_demo"))
            actions.addWidget(demo, 2, 1, 1, 2)
        watch(self, "lesson", lambda obj: obj.model.refresh() if obj.isVisible() else None, initial=False)
        self.timer = QTimer(self)
        self.timer.setInterval(learn.INTERVAL_MS)
        self.timer.timeout.connect(self.model.tick)
        self.resize(450, 365)
        area = window.screen().availableGeometry()
        self.move(max(area.left(), window.frameGeometry().center().x() - self.width()//2),
                  max(area.top(), window.frameGeometry().center().y() - self.height()//2))

    def showEvent(self, event):
        super().showEvent(event)
        self.model.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        self.unmark()
        super().hideEvent(event)

    def read_state(self, sources, preset):
        return read_state(self.host, sources, preset)

    def render(self, header, title, task, details, status, buttons):
        changed = any(label.text() != value for label, value in zip(
            (self.header, self.title, self.task, self.details, self.status), (header, title, task, details, status)))
        for label, value in zip((self.header, self.title, self.task, self.details, self.status),
                                (header, title, task, details, status)):
            label.setText(value)
        self.details.setVisible(bool(details))
        for key, label, enabled in buttons:
            self.actions[key].setText(label)
            self.actions[key].setEnabled(enabled)
        if changed:
            self.layout().activate()
            self.resize(self.width(), max(365, self.layout().totalHeightForWidth(self.width()) + 10))

    def finish(self):
        self.close()
        self.host._context_help.coach = None
        self.host.statusBar().showMessage(tr("Training complete"), 5000)
        self.highlight.deleteLater()
        self.deleteLater()

    def mark(self, key, reveal):
        target, rect = locate(self.host, key, reveal)
        self.highlight.point(target, rect)
        if reveal:
            area = self.host.screen().availableGeometry()
            point = target.mapToGlobal(rect.center())
            x = area.left()+12 if point.x() > area.center().x() else area.right()-self.width()-12
            self.move(x, min(area.bottom()-self.height()-12, max(area.top()+32, self.y())))

    def unmark(self):
        self.highlight.hide()
