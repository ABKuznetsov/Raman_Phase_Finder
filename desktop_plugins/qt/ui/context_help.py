"""Qt adapter for the shared offline help and learning contract."""
from PySide6.QtCore import QEvent, QObject, QPoint, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout, QWidget

from vibrational_finder.interface_model.language import tr
from .context_help_topics import resolve_help


class Mark(QFrame):
    def __init__(self, window):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setObjectName("learningMark")
        self.setStyleSheet("#learningMark {background: transparent; border: 3px solid #a477ff;}")
        self.hide()

    def point(self, target, rect):
        if not target.isVisible() or target.window() != self.window():
            self.hide()
            return
        origin = target.mapTo(self.parentWidget(), QPoint())
        self.setGeometry(rect.intersected(target.rect()).translated(origin))
        self.raise_()
        self.show()


class ContextHelpController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.enabled = False
        self.coach = None
        self.highlight = Mark(window)
        self.popup = QFrame(window, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.popup.setObjectName("contextHelpPopup")
        self.popup.setStyleSheet("#contextHelpPopup { background: #261e33; border: 2px solid #a477ff; }"
                                 "QLabel { color: #fff; background: transparent; }")
        layout = QVBoxLayout(self.popup)
        layout.setContentsMargins(15, 12, 15, 12)
        self.heading, self.body = QLabel(), QLabel()
        for label in (self.heading, self.body):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setFixedWidth(360)
            layout.addWidget(label)
        self.heading.setStyleSheet("font-size: 16px; font-weight: bold; color: #dac2ff;")
        self.hover = QTimer(self)
        self.hover.setInterval(45)
        self.hover.timeout.connect(self._hover)

    def open(self, page):
        from .learning_help import open_help
        open_help(self, page)

    def set_enabled(self, enabled):
        if bool(enabled) == self.enabled:
            return
        self.enabled = bool(enabled)
        app = QApplication.instance()
        if enabled:
            app.installEventFilter(self)
            app.setOverrideCursor(Qt.CursorShape.WhatsThisCursor)
            self.last_pos = None
            self.hover.start()
        else:
            self.hover.stop()
            app.removeEventFilter(self)
            app.restoreOverrideCursor()
            self.popup.hide()
            self.highlight.hide()
        button = self.window._layout_state.help_button
        if button is not None:
            with QSignalBlocker(button):
                button.setChecked(self.enabled)
        self.window.top_toolbar._apply_style(self.window._dark_theme)

    def _hover(self):
        pos = QCursor.pos()
        if pos == self.last_pos:
            return
        self.last_pos = pos
        widget = QApplication.widgetAt(pos)
        if widget and widget.window() == self.window:
            target, rect, _ = resolve_help(self.window, widget, pos)
            self.highlight.point(target, rect)

    def _show(self, widget, pos):
        target, rect, (title, body) = resolve_help(self.window, widget, pos)
        self.highlight.point(target, rect)
        self.heading.setText(title)
        self.body.setText(body + "\n\n" + tr("Esc or Help to exit"))
        self.popup.adjustSize()
        area = self.window.screen().availableGeometry()
        width, height = self.popup.width(), self.popup.height()
        x = pos.x() + 16 if pos.x() + width + 16 < area.right() else pos.x() - width - 16
        self.popup.move(max(area.left(), x), max(area.top(), min(pos.y()+12, area.bottom()-height)))
        self.popup.show()

    def eventFilter(self, watched, event):
        if not self.enabled or not isinstance(watched, QWidget):
            return False
        kind = event.type()
        E = QEvent.Type
        if watched == self.window and kind == E.Hide:
            self.set_enabled(False)
            return False
        if watched.window() not in (self.window, self.popup):
            return False
        if kind in (E.ShortcutOverride, E.KeyPress, E.KeyRelease):
            if kind == E.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.set_enabled(False)
            event.accept()
            return True
        if watched.window() == self.popup:
            if kind == E.MouseButtonPress:
                self.popup.hide()
            return False
        button = self.window._layout_state.help_button
        if watched is button or (button and button.isAncestorOf(watched)):
            return False
        if kind == E.MouseButtonPress:
            self._show(watched, event.globalPosition().toPoint())
        elif kind in (E.MouseMove, E.Enter):
            if hasattr(event, "globalPosition"):
                target, rect, _ = resolve_help(self.window, watched, event.globalPosition().toPoint())
                self.highlight.point(target, rect)
            return False
        elif kind not in (E.MouseButtonRelease, E.MouseButtonDblClick, E.ContextMenu, E.Wheel,
                          E.ToolTip, E.TouchBegin, E.TouchEnd, E.Gesture):
            return False
        event.accept()
        return True
