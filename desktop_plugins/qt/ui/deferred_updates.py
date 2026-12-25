"""Qt renderer for the same shell and core update session used by Tk."""
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from vibrational_finder import component_updates as updates
from vibrational_finder.component_updates import text, title


class UpdateDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.controller = updates.Controller(self.after, self.present)
        self.setWindowTitle(text("Raman updates", "Обновления Raman"))
        self.resize(580, 440)
        self.setSizeGripEnabled(True)
        body = QVBoxLayout(self)
        body.setContentsMargins(16, 16, 16, 16)
        body.setSpacing(10)
        self.tabs = QTabWidget()
        body.addWidget(self.tabs, 1)
        self.views = {}
        for part in updates.PARTS:
            page = QWidget()
            self.tabs.addTab(page, title(part))
            layout = QVBoxLayout(page)
            version = QLabel()
            font = version.font()
            font.setBold(True)
            version.setFont(font)
            layout.addWidget(version)
            notes = QPlainTextEdit(readOnly=True)
            notes.setAccessibleName(text("Release notes", "Изменения в выпуске"))
            layout.addWidget(notes, 1)
            row = QHBoxLayout()
            layout.addLayout(row)
            buttons = []
            for action, label in (("rollback", text("Roll back", "Откатить")),
                                  ("reset", text("Restore bundled", "Вернуть встроенную")),
                                  ("install", text("Install", "Установить"))):
                if part == "plugins":
                    if action != "install":
                        continue
                    label = text("Open catalog", "Открыть каталог")
                button = QPushButton(label)
                button.setAutoDefault(False)
                button.clicked.connect(lambda _, p=part, a=action: self.activate(p, a))
                if action == "install":
                    row.addStretch(1)
                row.addWidget(button)
                buttons.append(button)
            self.views[part] = version, notes, buttons
        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        body.addWidget(self.status)
        self.bar = QProgressBar(minimum=0, maximum=0, textVisible=False)
        self.bar.setFixedHeight(5)
        body.addWidget(self.bar)
        self.auto = QCheckBox(text("Check on startup once a day", "Проверять при запуске раз в сутки"))
        self.auto.setChecked(updates.preferences().get("startup", True))
        self.auto.clicked.connect(self.toggle)
        body.addWidget(self.auto)
        row = QHBoxLayout()
        body.addLayout(row)
        self.retry = QPushButton(text("Check again", "Проверить снова"))
        self.retry.clicked.connect(lambda: self.controller.check())
        row.addWidget(self.retry)
        row.addStretch(1)
        self.later = QPushButton()
        self.later.clicked.connect(self.reject)
        row.addWidget(self.later)

    def after(self, delay, callback):
        QTimer.singleShot(delay, self, callback)

    def present(self):
        c = self.controller
        if c.offers and not c.busy and not c.status:
            self.tabs.setCurrentIndex(list(self.views).index(next(iter(c.offers))))
        for part, (version, notes, buttons) in self.views.items():
            info, detail, install, previous, reset = c.view(part)
            version.setText(info)
            notes.setPlainText(detail)
            if part == "plugins":
                buttons[0].setEnabled(install)
                continue
            buttons[0].setText(text("Roll back", "Откатить") + (" " + previous if previous else ""))
            for button, enabled in zip(buttons, (previous, reset, install)):
                button.setEnabled(bool(enabled))
        self.status.setText(c.status or updates.hint(c))
        self.bar.setVisible(bool(c.pending or c.busy))
        self.retry.setEnabled(not c.pending and not c.busy)
        self.later.setEnabled(not c.busy)
        self.later.setText(text("Later", "Позже") if c.offers else text("Close", "Закрыть"))
        self.show()
        self.raise_()

    def toggle(self, checked):
        try:
            updates.save(startup=checked)
        except OSError as exc:
            self.auto.setChecked(not checked)
            self.status.setText(str(exc))

    def activate(self, part, action):
        if part == "plugins":
            self.reject()
            self.parent()._show_plugin_manager(browse=True)
            return
        if action == "install" or QMessageBox.question(self, title(part), updates.confirmation(action)) == QMessageBox.Yes:
            keep = True
            if action == "install" and isinstance(self.controller.offers.get(part), updates.Release):
                if question := updates.retention_question(part):
                    reply = QMessageBox.question(self, title(part), question,
                                                 QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
                    if reply == QMessageBox.Cancel:
                        return
                    keep = reply == QMessageBox.Yes
            self.controller.change(part, action, keep_previous=keep)

    def reject(self):
        if not self.controller.busy:
            self.controller.cancel()
            super().reject()


def update_controller(window):
    if not hasattr(window, "_raman_updates"):
        window._raman_updates = UpdateDialog(window)
    return window._raman_updates.controller
