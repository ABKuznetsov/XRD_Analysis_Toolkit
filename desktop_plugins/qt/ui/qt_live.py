"""Rebind the open Qt window without replacing editors, views or the current project."""
from PySide6.QtCore import QSignalBlocker, QSize, Qt

from .qt_workbench import adapt_toolbar, sync_plot_actions
from .theme import apply_window_theme


def resize_controls(w, prefs):
    scale = prefs.button_scale / 100
    size = round(20 * scale)
    for button in w.tools.values():
        button.setIconSize(QSize(size, size))
        button.setFixedHeight(round(32 * scale))
    adapt_toolbar(w)
    w.main.widget(0).setMinimumWidth(max(180, 8 + w.order_row.sizeHint().width(),
                                         8 + w.order_buttons[0].sizeHint().width()))
    bar = w.plot_bar
    height = max(28, round(32 * max(scale, prefs.text_scale / 100)))
    for i in range(bar.layout().count()):
        section = bar.layout().itemAt(i).widget()
        section.setFixedHeight(height)
        for j in range(section.layout().count()):
            section.layout().itemAt(j).widget().setFixedHeight(height)
    for button in w.alignment_buttons.values():
        button.setFixedWidth(height)
    w.offset_percent.setMinimumWidth(w.offset_percent.fontMetrics().horizontalAdvance("150%") + 2)
    _fit_aspect(w)
    bar.layout().invalidate()
    bar.updateGeometry()
    for table in (w.table, w.catalog.results, w.catalog.selected, w.results.view):
        table.verticalHeader().setDefaultSectionSize(max(21, round(26 * prefs.table_scale / 100)))
    if hasattr(w, "note_editor"):
        w.note_editor.fold()


def _fit_aspect(w):
    w.aspect.setMinimumWidth(max(77, w.aspect.fontMetrics().horizontalAdvance(w.aspect.currentText()) + 56))


def sync_graph_controls(w):
    opts = w.controller.plot_options
    sync_plot_actions(w)
    for widget, value in ((w.grid, w.controller.current.grid), (w.plot_actions["grid"], w.controller.current.grid),
                          (w.compare, w.controller.current.compare), (w.normalize, opts.normalize),
                          (w.monochrome, opts.monochrome)):
        with QSignalBlocker(widget):
            widget.setChecked(value)
    with QSignalBlocker(w.offset):
        w.offset.setValue(opts.offset)
        w.offset_percent.setText(f"{opts.offset}%")
    with QSignalBlocker(w.aspect):
        values = list(w.workbench.aspects)
        if opts.aspect and opts.aspect not in values:
            values.append(opts.aspect)
        if [w.aspect.itemText(i) for i in range(w.aspect.count())] != values:
            w.aspect.clear()
            w.aspect.addItems(values)
        w.aspect.setCurrentText(opts.aspect)
        _fit_aspect(w)
    w.alignment_buttons[opts.alignment].setChecked(True)
    w.canvas_frame.arrange()


def _inspector(w):
    # Keep numeric entries and choice IDs intact, even if an action has unsaved edits.
    groups = w.interface.groups
    with QSignalBlocker(w.group_picker):
        for i, group in enumerate(groups):
            w.group_picker.setItemText(i, group)
    w.action_groups = dict(zip(groups, w.action_groups.values()))
    for action in w.interface.actions:
        item = w.controls.get("action:" + action.id)
        if item:
            item.setText(action.label)
            item.setToolTip(action.description)
            item.setShortcut(action.shortcut)
        if action.id in w.intro_buttons:
            w.intro_buttons[action.id].setText(action.label)
        if action.id not in w.form_labels:
            continue
        title, description, button, captions = w.form_labels[action.id]
        title.setText(action.label)
        if description is not None:
            description.setText(action.description)
        button.setText(action.label)
        for field in action.parameters:
            if field.id not in captions:
                continue
            captions[field.id].setText(field.label)
            if field.kind == "choice":
                combo = w.editors[action.id][field.id].__self__
                with QSignalBlocker(combo):
                    for i in range(combo.count()):
                        combo.setItemText(i, w.txt(combo.itemData(i)))


def _translate(w):
    from ..interface_model.layout import LAYOUT_HINT
    from ..workspace import column_labels
    tr = w.txt
    for setter, key in w.ui_text:
        setter(tr(key))
    for menu in w.interface.menus:
        w.menus[menu.id].setTitle(menu.label)
    w.topics = w.controller.host.help_topics()
    w.toolbar.setWindowTitle(tr("Project"))
    w.tree_title.setText(w.spec.tree_title)
    w.search.setPlaceholderText(tr("Find in project"))
    w.details.setPlaceholderText(tr("Select data in the project tree."))
    w.journal.setWindowTitle(tr("History log"))
    w.tutorial.setWindowTitle(tr("Tutorial"))
    for group in w.workbench.toolbar:
        for key, title, *_ in group:
            button = w.tools[key]
            button.setText(title)
            button.setAccessibleName(title)
            button.setToolTip(title)
    w.tools["layout"].setToolTip(tr(LAYOUT_HINT))
    labels = dict(w.workbench.labels)
    w.tools["mark"].setToolTip(labels["mark"])
    for key, button in zip(("add", "up", "down"), w.order_buttons):
        button.setText(labels[key])
    w.order_label.setText(labels["order"])
    w.compare.setText(labels["compare" if w.controller.current.compare else "single"])
    w.aspect_label.setText(labels["aspect"])
    w.offset_label.setText(w.spec.plot_controls.offset)
    w.normalize.setText(w.spec.plot_controls.normalize)
    w.monochrome.setText(w.spec.plot_controls.monochrome)
    w.zero.setText(labels["zero"])
    w.zero.setToolTip(tr("Shift the scale and markers by the fitted zero. Data stay unchanged."))
    for name, title in w.workbench.plot_menu:
        w.plot_actions[name].setText(title)
    if w.workbench.point_actions:
        for key in ("point_edit", "select_peaks", "clear_peaks"):
            getattr(w, key).setText(labels[key])
    if hasattr(w, "note_editor"):
        w.note_editor.caption(w.controller.notes.current)
    _inspector(w)
    w.catalog.retranslate()
    w.results.retranslate(tr)
    catalog = w.interface.catalog
    for page, title in ((w.catalog.page, catalog.title), (w.forms, w.spec.inspector_title),
                        (w.summary, catalog.detail_title)):
        w.tabs.setTabText(w.tabs.indexOf(page), title)
    item = w.items.get(w.controller.current.selection, {})
    points = w.table.points
    points.spec = w.spec
    points.labels = column_labels(w.spec, item)
    if points.columns:
        points.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(points.columns) - 1)
    count = len(item.get("x", ()))
    for page, title in ((w.catalog.results, catalog.results_title), (w.table, f"{w.spec.table_title}  ·  {count}"),
                        (w.details, tr("Project data")), (w.results, tr("Results"))):
        w.bottom.setTabText(w.bottom.indexOf(page), title)
    w.candidate_list_label.setText(w.bottom.tabText(w.bottom.currentIndex()))
    w.chart.spec, w.chart.workbench = w.spec, w.workbench


def apply_interface(w, previous, prefs):
    language = previous.language != prefs.language
    scaled = (previous.text_scale, previous.button_scale, previous.table_scale) != (
        prefs.text_scale, prefs.button_scale, prefs.table_scale)
    old_dark = w.dark
    if previous.theme != prefs.theme:
        w.apply_theme(prefs.theme)
    if scaled and old_dark == w.dark:
        apply_window_theme(w, w.dark)
    if not w.workbench:
        return
    if w.interface is not w.controller.spec:
        w.interface = w.controller.spec
        w.workbench = w.controller.workbench
        w.spec = w.interface.workspace
        for cmd in w.interface.commands:
            w.controls[cmd.id].setText(cmd.label)
            w.controls[cmd.id].setShortcut(cmd.shortcut)
    if language:
        w.txt = w.controller.host.text
        _translate(w)
    if scaled or language:
        resize_controls(w, prefs)
    if (previous.subscript, previous.superscript) != (prefs.subscript, prefs.superscript):
        from .formula_keys import IndexKeys, index_hint
        for binding in w.findChildren(IndexKeys):
            binding.prefs = prefs
            binding.parent().setToolTip(index_hint(prefs))
