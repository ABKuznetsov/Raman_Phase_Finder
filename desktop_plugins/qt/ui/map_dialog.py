"""Native Qt editor for the shared Raman mapping workspace."""

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QPushButton, QVBoxLayout, QWidget,
)

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model import map_view as view


def _button(row, label, action):
    button = QPushButton(tr(label))
    button.setAutoDefault(False)
    button.clicked.connect(lambda: action())
    row.addWidget(button)
    return button


def _row(layout):
    row = QHBoxLayout()
    layout.addLayout(row)
    return row


class Calibration(QDialog):
    def __init__(self, parent, shape):
        super().__init__(parent)
        self.setWindowTitle(tr("Map calibration"))
        self.axis_path = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(view.dimensions(shape)))
        form = QFormLayout()
        layout.addLayout(form)
        self.fields = []
        for label, default in parent.ui.spec.calibration:
            field = QLineEdit(default)
            self.fields.append(field)
            form.addRow(tr(label), field)
        layout.addWidget(QLabel(tr(view.CALIBRATION_HINT)))
        self.axis = _button(layout, "Load shift axis from text…", self.choose_axis)
        row = _row(layout)
        row.addStretch()
        _button(row, "Cancel", self.reject)
        _button(row, "Import", self.accept).setDefault(True)

    def choose_axis(self):
        self.axis_path, label = view.axis_selection(self.axis_path, lambda: QFileDialog.getOpenFileName(
            self, tr("One Raman shift per line"), "", "*.txt *.csv *.dat",
        )[0])
        self.axis.setText(label)
        for field in self.fields[:2]:
            field.setEnabled(not self.axis_path)


class MapCanvas(QWidget):
    def __init__(self, interaction):
        super().__init__()
        self.ui = interaction
        self.setMinimumSize(720, 300)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            self.pen = painter
            painter.fillRect(self.rect(), QColor(view.BACKGROUND))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            self.ui.draw(self, self.width(), self.height())

    def image(self, x, y, w, h, rgb):
        self.pen.drawImage(x, y, QImage(rgb, w, h, w*3, QImage.Format.Format_RGB888))

    def text(self, x, y, label, anchor="center"):
        metrics = self.pen.fontMetrics()
        extent = metrics.horizontalAdvance(label)
        shift = {"center": extent/2, "left": 0, "right": extent}[anchor]
        self.pen.setPen(QColor(view.INK))
        self.pen.drawText(QPointF(x-shift, y+(metrics.ascent()-metrics.descent())/2), label)

    def line(self, points, color, width):
        self.pen.setPen(QPen(QColor(color), width))
        self.pen.drawPolyline(QPolygonF([QPointF(*p) for p in points]))

    def box(self, x, y, right, bottom, color, width):
        rect = QRectF(x, y, right-x, bottom-y)
        if width:
            self.pen.setPen(QPen(QColor(color), width))
            self.pen.drawRect(rect)
        else:
            self.pen.fillRect(rect, QColor(color))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            self.ui.press(pos.x(), pos.y())
            self.update()

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        self.ui.move(pos.x(), pos.y())
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            self.ui.release(pos.x(), pos.y())
            self.update()


class MapDialog(QDialog):
    def __init__(self, parent, editor):
        super().__init__(parent)
        self.ui = editor.bind(self)
        self.setWindowTitle(tr(self.ui.spec.title))
        self.resize(*self.ui.spec.size)
        self.added = False
        self.widgets = {}
        self.rows = QVBoxLayout(self)
        self.ui.mount()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.ui.tick)
        self.timer.start(self.ui.spec.poll_ms)
        self.finished.connect(lambda _: self.timer.stop())

    def add_row(self, items, invoke):
        if items[0].kind == "canvas":
            canvas = MapCanvas(self.ui)
            self.widgets[items[0].id] = canvas
            self.rows.addWidget(canvas, 1)
            return
        row = _row(self.rows)
        for item in items:
            def activate(*_, key=item.id):
                invoke(key)

            if item.kind == "button":
                widget = _button(row, item.label, activate)
            else:
                if item.kind == "choice":
                    widget = QComboBox()
                    widget.setMinimumContentsLength(12)
                    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                    widget.activated.connect(activate)
                elif item.kind == "entry":
                    widget = QLineEdit()
                    widget.setFixedWidth(105)
                    widget.returnPressed.connect(activate)
                else:
                    widget = QLabel(tr(item.label) if item.label else "")
                    widget.setTextFormat(Qt.TextFormat.PlainText)
                    widget.setWordWrap(item.kind == "status")
                row.addWidget(widget, int(item.expand))
            self.widgets[item.id] = widget

    def display(self, item, enabled, value):
        widget = self.widgets[item.id]
        if item.kind == "canvas":
            widget.update()
            return
        if item.kind in {"button", "entry", "choice"}:
            widget.setEnabled(enabled)
        if item.kind == "choice":
            names, index = value
            widget.clear()
            widget.addItems(names)
            widget.setCurrentIndex(index)
        elif value is not None:
            widget.setText(value)

    def value(self, key):
        widget = self.widgets[key]
        return widget.currentIndex() if isinstance(widget, QComboBox) else widget.text()

    def choose_file(self, title):
        return QFileDialog.getOpenFileName(self, title, "", "NumPy (*.npy)")[0]

    def calibrate(self, shape):
        dialog = Calibration(self, shape)
        try:
            if dialog.exec():
                return tuple(f.text() for f in dialog.fields), dialog.axis_path
        finally:
            dialog.deleteLater()

    def prompt(self, title, prompt, text):
        value, ok = QInputDialog.getText(self, title, prompt, text=text)
        return value if ok else None

    def finish(self, added):
        if added is None:
            self.reject()
        else:
            self.added = added
            self.accept()
