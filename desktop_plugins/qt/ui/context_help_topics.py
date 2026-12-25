"""Translate Qt widgets and header positions to shared Raman help targets."""
from PySide6.QtCore import QPoint, QRect
from vibrational_finder.interface_model.learning import COLUMNS, ELEMENTS, PROCESSING, article, plugin_article


def controls(w):
    bar, side = w.plot_control_bar, w.composition_panel
    items = dict(w.top_toolbar._button_widgets)
    items.update(help=w._layout_state.help_button, layout=w._layout_state.pin_button,
                 more=w.top_toolbar.more_button, tree=w.project_tree, series=w.add_series_button,
                 plot=w.spectrum_plot, mode=bar.spectrum_display_mode, aspect=bar.plot_aspect_mode,
                 normalize=bar.normalize_checkbox, offset=bar.offset_slider,
                 calibrate=bar.axis_calibration_checkbox, black=bar.all_observed_black_button,
                 elements=side.element_table, query=side.query_edit, find=side.search_button,
                 clear=side.reset_button, candidates=w.candidate_workspace.table,
                 accepted=w.accepted_components_workspace.table, processing=w.action_bar,
                 result=w.candidate_workspace.result_help, details=w._sidebar_tabs["details"])
    for key, section in w.action_bar._preprocessing_sections.items():
        name = {"background": "baseline", "bands": "peak_editor", "calibration": "calibrate"}.get(key, key)
        items.setdefault(name, section.toggle)
    return items


def locate(w, key, reveal=False):
    tab = ("elements" if key in ELEMENTS else "processing" if key in PROCESSING
           else "details" if key == "details" else None)
    if tab and reveal:
        w.show_sidebar(tab)
    items = controls(w)
    column = COLUMNS.index(key) if key in COLUMNS else None
    target = items.get("candidates" if column is not None else key)
    if reveal and key in PROCESSING and target is not None and key != "processing":
        w.action_bar.processing_scroll.ensureWidgetVisible(target)
    if tab and w.right_tabs.currentWidget() != w._sidebar_tabs[tab]:
        tabs = w.right_tabs.tabBar()
        return tabs, tabs.tabRect(w.right_tabs.indexOf(w._sidebar_tabs[tab]))
    if target is None or not target.isVisible():
        if key in ("export", "residual"):
            menu = w.menuBar()
            name = "file" if key == "export" else "search"
            index = next(i for i, section in enumerate(w.presentation.menus) if section.id == name)
            return menu, menu.actionGeometry(menu.actions()[index])
        target = w.top_toolbar.more_button
        if not target.isVisible():
            target = w.menuBar()
    if column is not None and target == items["candidates"]:
        header = target.horizontalHeader()
        if reveal:
            target.horizontalScrollBar().setValue(0 if column < 3 else target.horizontalScrollBar().maximum())
        return header.viewport(), QRect(header.sectionViewportPosition(column), 0,
                                        header.sectionSize(column), header.height())
    return target, target.rect()


def resolve_help(w, widget, position):
    items = controls(w)
    reverse = {value: key for key, value in items.items() if value is not None}
    tabs = w.right_tabs.tabBar()
    current = widget
    while current is not None:
        if descriptor := getattr(current, "_raman_help", None):
            if topic := plugin_article(descriptor):
                return current, current.rect(), topic
        if current == tabs:
            index = tabs.tabAt(tabs.mapFromGlobal(position))
            for key, page in w._sidebar_tabs.items():
                if w.right_tabs.indexOf(page) == index:
                    return tabs, tabs.tabRect(index), article(key)
        if current in reverse:
            key = reverse[current]
            if key == "candidates":
                header = current.horizontalHeader()
                column = header.logicalIndexAt(header.viewport().mapFromGlobal(position).x())
                if 0 <= column < len(COLUMNS):
                    key = COLUMNS[column]
            target, rect = locate(w, key)
            return target, rect, article(key)
        current = current.parentWidget()
    return widget, widget.rect(), article("workspace")


def read_state(w, sources, preset):
    from vibrational_finder.interface_model.learning import facts, scores
    from vibrational_finder.plugin_api.frontend import ALL_SELECTED
    project, ui = w.project, w.project.ui
    table = w.candidate_workspace.table
    sample = w.active_spectrum()
    tab = next((name for name, page in w._sidebar_tabs.items() if w.right_tabs.currentWidget() == page), "")
    scored, gain = scores(w.candidate_workspace._phase_rows.values())
    scored = scored or bool(w.candidate_workspace._results and not w.candidate_workspace._phase_rows)
    connected = any(check.isChecked() and check.property("hasReferences")
                    for check in w.source_settings_panel.source_checkboxes.values())
    return facts(sample.name if sample else "", sources=sources, preset=preset, tab=tab,
                 library=connected,
                 series=project.series, query=w.composition_panel.query_edit.text().strip(),
                 clear=not w.element_states and not w.composition_panel.query_edit.text().strip(),
                 bands=project.sample_bands.get(project.active_spectrum_key),
                 band_selected=w.band_information_card.isVisible(), candidates=table.rowCount(),
                 scored=scored, gain=gain, preview=table.currentRow() >= 0,
                 accepted=w.accepted_components_workspace.table.rowCount(),
                 multiple=len(project.spectrum_order_ids) > 1, checked=len(project.visible_observed_keys) > 1,
                 overlay=ui.display_mode == ALL_SELECTED, normalized=ui.normalization_mode != "none",
                 offset=ui.multi_offset != 10, black=w.plot_control_bar.all_observed_black_button.isChecked(),
                 grid=ui.plot_view_settings.get("grid_visible"), saved=w.document.path and not w.document.dirty)
