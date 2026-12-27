"""Native Qt editor for the shared Raman mapping workspace."""

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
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
        for label, default in view.calibration_fields(parent.ui.spec.calibration, shape):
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
        self.setMinimumSize(460, 220)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def wheelEvent(self,event):
        if self.ui.scene and event.position().x()<self.width()*.48:
            self.ui.scroll(event.angleDelta().y() or event.pixelDelta().y())
            event.accept()
        else:
            super().wheelEvent(event)

    def mouseDoubleClickEvent(self,event):
        if self.ui.scene and event.position().x()<self.width()*.48:
            self.ui.scene.camera = [-32,63]
            self.ui.scene.set_plane(0,0,0)
            self.ui.repaint()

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

    def axis_text(self,x,y,label,color,size,angle=0,anchor="center"):
        self.pen.save()
        self.pen.translate(x,y)
        self.pen.rotate(-angle)
        font = self.pen.font()
        font.setPointSizeF(size)
        self.pen.setFont(font)
        self.pen.setPen(QColor(color))
        metrics = self.pen.fontMetrics()
        extent = metrics.horizontalAdvance(label)
        shift = {"center": extent/2, "left": 0, "right": extent}[anchor]
        self.pen.drawText(QPointF(-shift,(metrics.ascent()-metrics.descent())/2),label)
        self.pen.restore()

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
        self.tabs = parent if editor.embedded else None
        self.ui = editor.bind(self)
        self.setWindowTitle(tr(self.ui.spec.title))
        self.resize(*self.ui.spec.size)
        self.added = False
        self.widgets = {}
        self.rows = QVBoxLayout(self)
        self.ui.mount()
        plot = self.widgets["plot"]
        plot.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        plot.customContextMenuRequested.connect(self._map_menu)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.ui.tick)
        self.timer.start(self.ui.spec.poll_ms)
        self.finished.connect(lambda _: self.timer.stop())

    def _map_menu(self,pos):
        from PySide6.QtWidgets import QMenu
        if self.ui.editor.busy or not self.ui.editor.preview:
            return
        menu = QMenu(self)
        if self.ui.scene:
            actions = {menu.addAction(label):op for label,op in self.ui.scene.actions(pos.x(),pos.y()) if not self.tabs or op!="identify"}
            actions[menu.addAction(tr("Save view…"))] = self.save_view
            selected = actions.get(menu.exec(self.widgets["plot"].mapToGlobal(pos)))
            menu.deleteLater()
            self.ui.volume_action(selected)
            return
        frame = self.ui.editor.preview
        toggle = None
        if frame.heatmap.recipe:
            toggle = menu.addAction(tr("Heatmap" if frame.heatmap.field else "By phase"))
        add = menu.addAction(tr("Add spectrum to project"))
        identify = None if self.tabs else menu.addAction(tr("Identify phases in selection"))
        action = menu.exec(self.widgets["plot"].mapToGlobal(pos))
        menu.deleteLater()
        if toggle is not None and action==toggle:
            self.ui.request(self.ui.editor.toggle_phases)
        elif identify and action==identify:
            self.ui.identify()
        elif action==add:
            self.ui.invoke("add")

    def save_view(self):
        path,_ = QFileDialog.getSaveFileName(self,tr("Save view…"),"Raman-3D.png","PNG (*.png)")
        if path:
            self.widgets["plot"].grab().save(path,"PNG")

    def build_series(self):
        self.forms = {}
        row = _row(self.rows)
        for maps in (True,False):
            panel = QWidget()
            layout = QHBoxLayout(panel)
            layout.setContentsMargins(0,0,0,0)
            name = QLineEdit()
            name.setMaxLength(128)
            name.setPlaceholderText(tr("Section name" if maps else "Spectrum name"))
            name.setToolTip(name.placeholderText())
            group = QComboBox()
            group.setEditable(True)
            group.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            group.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            group.setMinimumContentsLength(6)
            group.lineEdit().setMaxLength(128)
            group.setToolTip(tr("Choose a series or type a new name."))
            layout.addWidget(name,1)
            layout.addWidget(group,1)
            def copy(m=maps,n=name,g=group):
                self.ui.copy(m,n.text(),g.currentText())
            _button(layout,"Copy to series",copy)
            row.addWidget(panel,48 if maps else 52)
            self.forms[maps] = panel,name,group

    def series_controls(self,frame,scene,ready):
        self.widgets["plane"].setVisible(bool(scene and not scene.slice_view))
        self.widgets["plane"].setText(view.plane_caption(scene))
        self.widgets["volume"].setText("2D" if scene and not scene.slice_view else "3D")
        self.widgets["whole"].setText(tr(view.mean_caption(scene)))
        for key in ("coordinates","origin","selection","interval","low","high","band","info"):
            self.widgets[key].setVisible(not scene and not self.tabs)
        self.widgets["hint"].hide()
        self.widgets["plot"].setToolTip("" if self.tabs else self.widgets["hint"].text())
        self.widgets["stop"].setVisible(not ready)
        if self.tabs:
            for key in ("remove","status","cancel","add","selection","info"):
                self.widgets[key].hide()
            self.widgets["volume"].setVisible(bool(frame and frame.layer.data.depths))
            self.widgets["keep"].setVisible(ready and self.ui.editor.changed)
        for maps,(panel,name,group) in self.forms.items():
            visible = bool(frame and self.ui.editor.embedded)
            panel.setVisible(visible)
            panel.setEnabled(ready and (not maps or self.ui.can_copy_map()))
            if visible:
                default, groups = self.ui.suggestions(maps)
                if not name.isModified():
                    name.setText(default)
                if [group.itemText(i) for i in range(group.count())]!=groups:
                    previous = group.currentText()
                    group.clear()
                    group.addItems(groups)
                    if previous:
                        group.setEditText(previous)

    def copied(self,maps,group):
        self.forms[maps][1].setModified(False)
        host = self.tabs.host
        host._refresh_project_tree()
        if not maps:
            host.set_active_spectrum(host.project.active_spectrum_key)
            self.tabs.setCurrentIndex(1)

    def add_row(self, items, invoke):
        if items[0].kind == "canvas":
            canvas = MapCanvas(self.ui)
            self.widgets[items[0].id] = canvas
            self.rows.addWidget(canvas, 1)
            self.build_series()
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
                    widget.setMinimumContentsLength(9)
                    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                    widget.activated.connect(activate)
                elif item.kind == "entry":
                    widget = QLineEdit()
                    widget.setFixedWidth(78)
                    widget.returnPressed.connect(activate)
                else:
                    widget = QLabel(tr(item.label) if item.label else "")
                    widget.setTextFormat(Qt.TextFormat.PlainText)
                    widget.setWordWrap(item.id in {"status", "info", "hint", "selection"})
                row.addWidget(widget, int(item.expand))
            if self.tabs and item.id == "load":
                row.addStretch(1)
            self.widgets[item.id] = widget

    def display(self, item, enabled, value):
        widget = self.widgets[item.id]
        if item.kind=="status" and self.tabs:
            bar = self.tabs.host.statusBar()
            if value:
                bar.showMessage(value, 0 if self.ui.editor.busy else 6500)
            elif bar.currentMessage()==widget.text():
                bar.clearMessage()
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


class MapTabs(QTabWidget):
    """Keep the live map editor when switching plots or moving to a second display."""

    def __init__(self, host, spectrum):
        super().__init__()
        from .language import watch
        self.host = host
        self.main_sizes = self.center_sizes = None
        self.panel = self.floating = None
        self.page = QScrollArea()
        self.page.setWidgetResizable(True)
        self.page.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setObjectName("spectrumMapTabs")
        self.tabBar().setObjectName("spectrumMapBar")
        self.tabBar().setDrawBase(False)
        self.tabBar().setExpanding(False)
        self.setTabBarAutoHide(True)
        self.addTab(spectrum, tr("Spectrum"))
        self.addTab(self.page, tr("Map"))
        self.setTabVisible(1, False)
        self.currentChanged.connect(self._activate)
        watch(self, "map_titles", MapTabs._translate)

    def _translate(self):
        self.setTabText(0, tr("Spectrum"))
        self.setTabText(1, tr("Map"))


    def sync(self):
        available = bool(self.host.document.state.maps)
        if not available:
            self.reset()
        self.setTabVisible(1, available)
        self.tabBar().setVisible(available)

    def show_map(self, index=None):
        self.sync()
        if not self.isTabVisible(1):
            return
        self.setCurrentIndex(1)
        if self.panel and index is not None:
            uid = self.host.document.state.maps[index].data.uid
            self.panel.ui.request(self.panel.ui.editor.open_saved, uid)

    def _activate(self, index):
        if index != 1:
            if self.center_sizes is not None:
                if self.main_sizes:
                    self.host.right_tabs.show()
                    self.host.workspace_splitter.setSizes(self.main_sizes)
                    self.main_sizes = None
                self.host.candidate_panel.show()
                self.host.center_splitter.setSizes(self.center_sizes)
                self.center_sizes = None
            return
        if self.floating:
            self.setCurrentIndex(0)
            self.floating.raise_()
            self.floating.activateWindow()
            return
        if self.center_sizes is None:
            self.center_sizes = self.host.center_splitter.sizes()
            self.host.candidate_panel.hide()
            if self.host.workspace_splitter.indexOf(self.host.right_tabs)>=0 and not self.host.right_tabs.isHidden():
                self.main_sizes = self.host.workspace_splitter.sizes()
                self.host.right_tabs.hide()
                widths = self.main_sizes.copy()
                widths[1] += widths[2] + self.host.workspace_splitter.handleWidth()
                widths[2] = 0
                self.host.workspace_splitter.setSizes(widths)
        if self.panel:
            self.panel.ui.request(self.panel.ui.editor.follow_active)
            self.panel.widgets["plot"].update()
            return
        from vibrational_finder.apps.map_workspace import document_maps
        editor = document_maps(self.host.document, embedded=True)
        self.panel = MapDialog(self, editor)
        self.panel.setWindowFlags(Qt.WindowType.Widget)
        self.move_button = _button(self.panel.rows.itemAt(0).layout(), "⋯", self.more)
        self.page.setWidget(self.panel)
        self.panel.finished.connect(self._finished)
        self.panel.show()

    def more(self):
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self.panel)
        ui = self.panel.ui
        for key in view.extra_actions(ui.scene):
            action = menu.addAction(tr(ui._controls[key].label))
            action.setEnabled(self.panel.widgets[key].isEnabled())
            action.triggered.connect(lambda checked=False,k=key:ui.invoke(k))
        menu.addAction(tr("Dock map" if self.floating else "Detach"),self.toggle_window)
        menu.popup(self.move_button.mapToGlobal(self.move_button.rect().bottomLeft()))
        menu.aboutToHide.connect(menu.deleteLater)

    def toggle_window(self):
        if self.floating:
            self.floating.close()
            return
        self.page.takeWidget()
        self.floating = QDialog(self.host)
        self.floating.setWindowTitle(self.panel.windowTitle())
        QVBoxLayout(self.floating).addWidget(self.panel)
        self.floating.resize(*self.panel.ui.spec.size)
        self.floating.finished.connect(self._dock)
        self.setCurrentIndex(0)
        self._translate()
        self.panel.show()
        self.floating.show()

    def _dock(self, *_):
        window, self.floating = self.floating, None
        self.page.setWidget(self.panel)
        self._translate()
        self.setCurrentIndex(1)
        self.panel.show()
        window.deleteLater()

    def _finished(self, result):
        added = self.panel.added
        self.reset()
        if result:
            self.host._refresh_project_tree()
            if added:
                self.activate_extracted(added)

    def activate_extracted(self, added):
        self.host.set_active_spectrum(self.host.project.active_spectrum_key)
        if added=="identify":
            self.host._set_search_mode("auto")
            self.host.start_match("")

    def reset(self):
        self.setCurrentIndex(0)
        if self.panel:
            self.panel.timer.stop()
            self.panel.ui.editor.close()
            if self.floating:
                self.floating.finished.disconnect(self._dock)
                self.floating.hide()
                self.floating.deleteLater()
                self.floating = None
            else:
                self.page.takeWidget()
            self.panel.deleteLater()
            self.panel = None
