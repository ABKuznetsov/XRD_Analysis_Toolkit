from __future__ import annotations

import math
from collections.abc import Mapping
from html import escape
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QApplication,
    QHeaderView,
    QFrame,
    QLabel,
    QPushButton,
    QSpinBox,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from xrd_finder.services.ccdc_service import extract_doi
from xrd_finder.services.cod_mirrors import cod_mirror_bases
from xrd_finder.finder.models import FinderResult
from xrd_finder.ui.theme import is_dark_theme, theme_colors
from xrd_finder.ui.formula_display import FormulaDisplayDelegate, formula_html
from xrd_finder.ui.space_group_display import space_group_html, SpaceGroupDisplayDelegate
from xrd_finder.ui.plot_view_settings import CollapsibleSection


class CopyableTableWidget(QTableWidget):
    """Copy scientific table selections as TSV, including whole-column labels."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        action = QAction('Copy', self)
        action.setShortcut(QKeySequence.StandardKey.Copy)
        action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        action.triggered.connect(self.copy_selection)
        self.addAction(action)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)

    def selected_text(self) -> str:
        selected = {(index.row(), index.column()) for index in self.selectedIndexes()}
        if not selected:
            return ''
        rows = sorted({row for row, _column in selected})
        columns = sorted({column for _row, column in selected})
        lines = []
        if rows == list(range(self.rowCount())):
            lines.append('\t'.join(self.horizontalHeaderItem(column).text()
                                   if self.horizontalHeaderItem(column) is not None else ''
                                   for column in columns))
        for row in rows:
            lines.append('\t'.join(self.item(row, column).text()
                                   if (row, column) in selected and self.item(row, column) is not None else ''
                                   for column in columns))
        return '\n'.join(lines)

    def copy_selection(self) -> None:
        text = self.selected_text()
        if text:
            QApplication.clipboard().setText(text)


class CompoundCardWidget(QWidget):
    cellFitRequested = Signal()
    fractionsRequested = Signal()
    refinementIterationsChanged = Signal(int)
    referenceResetRequested = Signal()

    def __init__(self, parent: QWidget | None = None, *, cod_base_url=None) -> None:
        super().__init__(parent)
        self.cod_base_url = cod_base_url or (lambda: cod_mirror_bases()[0])
        self.labels: dict[str, QLabel] = {}
        self.candidate_key: tuple[str, str] | None = None
        self.sample_labels: dict[str, QLabel] = {}
        self.sample_title: QLabel | None = None
        self.reference_title: QLabel | None = None
        self.tabs: QTabWidget | None = None
        self.sample_phase_table: QTableWidget | None = None
        self.atom_table: QTableWidget | None = None
        self.diffraction_table: QTableWidget | None = None
        self._sample_pattern_id = None
        self._sample_phase_names: dict[str, str] = {}
        self._sample_diffraction_sections: dict[str, CollapsibleSection] = {}
        self._sample_fit: FinderResult | None = None
        self._build_ui()

    def set_sample(
        self,
        pattern: object | None,
        phase_rows: list[list[str]] | None = None,
        *,
        phase_names: dict[str, str] | None = None,
        fit: FinderResult | None = None,
    ) -> None:
        data = self._sample_values(pattern)
        if phase_rows is not None:
            data['Sample Phases'] = str(len(phase_rows)) if phase_rows else 'none'
        self.cell_fit_button.setEnabled(pattern is not None and bool(phase_rows))
        self.fractions_button.setEnabled(pattern is not None and bool(phase_rows))
        if self.sample_title is not None:
            title = str(data.get("Sample Name", "") or "")
            self.sample_title.setText(title if title else "No sample selected")
        for key, label in self.sample_labels.items():
            text = str(data.get(key, "") or "")
            if key in {'Sample ID', 'Sample Date/time'}:
                label.setTextFormat(Qt.TextFormat.PlainText)
            label.setText(text if text else "-")
        self._set_table_rows(self.sample_phase_table, phase_rows)
        height = 55 + self.sample_phase_table.verticalHeader().defaultSectionSize() * min(max(len(phase_rows or ()), 1), 6)
        self.sample_phase_table.setFixedHeight(height)
        pattern_id = getattr(pattern, 'id', None)
        self._set_sample_diffraction(pattern_id, phase_names or {}, fit)
        if pattern is not None and self.tabs is not None and pattern_id != self._sample_pattern_id:
            self.tabs.setCurrentIndex(0)
        self._sample_pattern_id = pattern_id

    def _set_sample_diffraction(self, pattern_id, phase_names, fit):
        same_pattern = pattern_id == self._sample_pattern_id
        rebuild = not same_pattern or phase_names != self._sample_phase_names
        update_tables = rebuild or fit is not self._sample_fit
        self._sample_fit = fit
        if rebuild:
            expanded = {key for key, section in self._sample_diffraction_sections.items()
                        if same_pattern and section.toggle.isChecked()}
            for section in self._sample_diffraction_sections.values():
                self._sample_diffraction_layout.removeWidget(section)
                section.hide()
                section.deleteLater()
            self._sample_phase_names = dict(phase_names)
            self._sample_diffraction_sections.clear()
            for key, name in phase_names.items():
                content = QWidget()
                layout = QVBoxLayout(content)
                layout.setContentsMargins(0, 4, 0, 0)
                section = CollapsibleSection(name, content, expanded=key in expanded)
                section.toggle.setToolTip(key)
                section.toggle.toggled.connect(
                    lambda on, phase_key=key: self._populate_sample_diffraction(phase_key) if on else None
                )
                self._sample_diffraction_sections[key] = section
                self._sample_diffraction_layout.addWidget(section)
        self._sample_diffraction_widget.setVisible(bool(phase_names))
        if update_tables:
            for key, section in self._sample_diffraction_sections.items():
                if section.toggle.isChecked():
                    self._populate_sample_diffraction(key)

    def _populate_sample_diffraction(self, key: str) -> None:
        section = self._sample_diffraction_sections[key]
        layout = section.content.layout()
        if layout.count() == 0:
            table = self._table(["2θ fit (°)", "2θ sample (°)", "I rel.", "h", "k", "l"], stretch_columns={2})
            table.setObjectName("sampleDiffractionTable")
            table.setToolTip(
                "Angles are in the measured scan coordinates. ≈ marks the fitted position "
                "when no measured peak is assigned to the reflection."
            )
            layout.addWidget(table)
            layout.addWidget(QLabel("No calculated reflections for this phase."))
        table, empty = (layout.itemAt(i).widget() for i in range(2))
        rows = self._sample_diffraction_rows(key)
        self._set_table_rows(table, rows)
        table.setFixedHeight(46 + table.verticalHeader().defaultSectionSize() * min(len(rows), 8))
        table.setVisible(bool(rows))
        empty.setVisible(not rows)

    def _sample_diffraction_rows(self, key):
        fit = self._sample_fit
        phase = next((candidate for candidate in fit.candidates if candidate.entry_id == key), None) if fit else None
        if phase is None:
            return []
        observed = {}
        for peak in fit.observed_peaks:
            if not math.isfinite(peak.two_theta):
                continue
            for assignment in peak.assignments:
                if assignment.candidate_key == phase.candidate_key:
                    line = (assignment.calc_two_theta, assignment.hkl)
                    best = observed.get(line)
                    if best is None or abs(peak.two_theta-line[0]) < abs(best-line[0]):
                        observed[line] = peak.two_theta
        rows = []
        for i, angle in enumerate(phase.peak_two_theta):
            if not math.isfinite(angle):
                continue
            hkl = tuple(values[i] if i < len(values) else None for values in (phase.peak_h, phase.peak_k, phase.peak_l))
            measured = observed.get((angle, hkl))
            sample_angle = f"≈{angle:.3f}" if measured is None else f"{measured:.3f}"
            intensity = phase.peak_intensity[i] if i < len(phase.peak_intensity) else None
            rows.append([f"{angle:.3f}", sample_angle,
                         "—" if intensity is None else f"{intensity:.4g}",
                         *(str(value) if value is not None and any(hkl) else "—" for value in hkl)])
        return rows

    def set_candidate(self, candidate: Mapping[str, object] | None) -> None:
        data = dict(candidate or {})
        self.candidate_key = (str(data.get('Source', '')), str(data.get('Entry', ''))) if candidate else None
        if "Links" not in data:
            data["Links"] = self._links_html(data)

        aliases = {
            "Name": data.get("Phase", ""),
            "Mineral Name": data.get("Phase", ""),
            "Sample Name": data.get("Entry", ""),
            "Quality": self._quality_text(data),
            "Publication": self._publication_text(data),
            "Remarks": self._remarks_text(data),
            "Source of entry": data.get("Source", "") or data.get("Qual.", ""),
            "Link to orig. entry": data.get("Entry", ""),
            "Crystal system": data.get("Crystal system", ""),
            "Cell parameters": data.get("Cell", ""),
            "Estimated starting cell": self._estimated_cell_text(data),
            "Cell fit": self._cell_fit_text(data),
        }
        data.update({key: value for key, value in aliases.items() if key not in data or not data.get(key)})

        if self.reference_title is not None:
            title = str(data.get("Name", "") or data.get("Phase", "") or "")
            self.reference_title.setText(formula_html(title) if title else "No reference selected")

        for key, label in self.labels.items():
            text = str(data.get(key, "") or "")
            if key in {"Formula", "Name", "Mineral Name"}:
                text = formula_html(text)
            elif key == 'Space group':
                label.setToolTip(text)
                text = space_group_html(text)
            label.setText(text if text else "-")

        self._set_table_rows(self.atom_table, data.get("_AtomRows"))
        self._set_table_rows(self.diffraction_table, data.get("_DiffractionRows"))
        if candidate is not None and self.tabs is not None:
            self.tabs.setCurrentIndex(1)

    def _build_ui(self) -> None:
        colors = self._theme_colors()
        self.setStyleSheet(
            f"CompoundCardWidget {{ background: {colors['panel']}; color: {colors['text']}; }}"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        self.tabs.addTab(self._sample_tab(colors), "Sample")
        self.tabs.addTab(self._reference_tab(colors), "Reference")

    def _sample_tab(self, colors: dict[str, str]) -> QWidget:
        scroll = self._scroll_area(colors)
        content = QWidget()
        content.setStyleSheet(f"background: {colors['panel']}; color: {colors['text']};")
        scroll.setWidget(content)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.sample_title = self._section_title("No sample selected")
        layout.addWidget(self.sample_title)
        iteration_row = QHBoxLayout()
        iteration_row.addWidget(QLabel('Le Bail iterations'))
        self.le_bail_iterations = QSpinBox()
        self.le_bail_iterations.setRange(1, 100)
        self.le_bail_iterations.setValue(20)
        self.le_bail_iterations.setToolTip('Maximum refinement cycles. The calculation can stop earlier on convergence.')
        self.le_bail_iterations.valueChanged.connect(self.refinementIterationsChanged)
        iteration_row.addWidget(self.le_bail_iterations)
        layout.addLayout(iteration_row)
        self.cell_fit_button = QPushButton("Refine cell and profile (Le Bail)")
        self.cell_fit_button.setToolTip("Refine this sample's cells, peak shapes and intensities. Calculate structural mass fractions separately below.")
        self.cell_fit_button.clicked.connect(self.cellFitRequested)
        refinement_row = QHBoxLayout()
        refinement_row.addWidget(self.cell_fit_button, 1)
        self.reference_reset_button = QPushButton('Reset to reference')
        self.reference_reset_button.setToolTip('Restore this sample’s accepted phase cells from their reference CIFs.')
        self.reference_reset_button.clicked.connect(self.referenceResetRequested)
        refinement_row.addWidget(self.reference_reset_button)
        layout.addLayout(refinement_row)
        self.fractions_button = QPushButton('Recalculate phase fractions')
        self.fractions_button.setToolTip('Recalculate the current accepted profile and its estimated crystalline-phase mass fractions.')
        self.fractions_button.clicked.connect(self.fractionsRequested)
        layout.addWidget(self.fractions_button)
        self.sample_status = QLabel('')
        self.sample_status.setWordWrap(True)
        self.sample_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.sample_status)
        layout.addWidget(self._section_title("Sample provenance and measurement"))
        layout.addLayout(
            self._field_grid(
                [
                    ("Sample Name", "Sample name"),
                    ("Sample ID", "Sample ID"),
                    ("Sample Date/time", "Measurement date/time"),
                    ("Sample File", "Source file"),
                    ("Sample Method", "Method"),
                    ("Sample Wavelength", "Wavelength"),
                    ("Sample Units", "Axes"),
                    ("Sample Processing", "Processing"),
                    ("Sample Phases", "Accepted phases"),
                ],
                target=self.sample_labels,
            )
        )

        layout.addWidget(self._section_title("Notes"))
        notes = QLabel('-')
        notes.setWordWrap(True)
        notes.setTextFormat(Qt.TextFormat.PlainText)
        notes.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.sample_labels['Sample Notes'] = notes
        layout.addWidget(notes)

        layout.addWidget(self._section_title("Accepted phases"))
        self.sample_phase_table = self._table(
            [
                "Phase",
                "Formula",
                "Sp. gr.",
                "a",
                "b",
                "c",
                "alpha",
                "beta",
                "gamma",
                "V",
                "Est. wt.%",
                "I/Ic",
                "Cell scale",
                "FWHM",
                "eta",
            ],
            stretch_columns={0},
        )
        self.sample_phase_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.sample_phase_table.setItemDelegateForColumn(0, FormulaDisplayDelegate(self.sample_phase_table))
        self.sample_phase_table.setItemDelegateForColumn(1, FormulaDisplayDelegate(self.sample_phase_table))
        self.sample_phase_table.setItemDelegateForColumn(2, SpaceGroupDisplayDelegate(self.sample_phase_table))
        layout.addWidget(self.sample_phase_table)
        self._sample_diffraction_widget = QWidget()
        peak_sections = QVBoxLayout(self._sample_diffraction_widget)
        peak_sections.setContentsMargins(0, 0, 0, 0)
        peak_sections.addWidget(self._section_title("Diffraction data by phase"))
        self._sample_diffraction_layout = peak_sections
        self._sample_diffraction_widget.hide()
        layout.addWidget(self._sample_diffraction_widget)
        layout.addStretch(1)
        return scroll

    def _reference_tab(self, colors: dict[str, str]) -> QWidget:
        scroll = self._scroll_area(colors)
        content = QWidget()
        content.setStyleSheet(f"background: {colors['panel']}; color: {colors['text']};")
        scroll.setWidget(content)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.reference_title = self._section_title("No reference selected")
        layout.addWidget(self.reference_title)
        layout.addWidget(self._section_title("Phase classification"))
        layout.addLayout(
            self._field_grid(
                [
                    ("Name", "Name"),
                    ("Mineral Name", "Mineral Name"),
                    ("Formula", "Formula"),
                    ("I/Ic*", "I/Ic*"),
                    ("Sample Name", "Sample Name"),
                    ("Quality", "Quality"),
                ]
            )
        )

        layout.addWidget(self._section_title("References"))
        layout.addLayout(
            self._field_grid(
                [
                    ("Publication", "Publication"),
                    ("Remarks", "Remarks / conditions"),
                    ("Source of entry", "Source of entry"),
                    ("Link to orig. entry", "Link to orig. entry"),
                ]
            )
        )
        self.labels["Links"] = QLabel("-")
        self.labels["Links"].setWordWrap(True)
        self.labels["Links"].setOpenExternalLinks(True)
        self.labels["Links"].setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.labels["Links"].setStyleSheet(
            f"color: {colors['link']}; padding: 2px 4px; background: {colors['bg']};"
        )
        layout.addWidget(self.labels["Links"])

        layout.addWidget(self._section_title("Crystal structure"))
        layout.addLayout(
            self._field_grid(
                [
                    ("Space group", "Space group"),
                    ("Crystal system", "Crystal system"),
                    ("Cell parameters", "Source cell"),
                    ("Estimated starting cell", "Estimated starting cell"),
                    ("Cell fit", "Approximate fit"),
                ]
            )
        )

        self.atom_table = self._table(["Site", "El", "x", "y", "z", "Occ.", "B"], stretch_columns={0, 6})
        self.atom_table.setMinimumHeight(260)
        layout.addWidget(self.atom_table, 2)

        layout.addWidget(self._section_title("Diffraction data"))
        self.diffraction_table = self._table(["d [A]", "2theta", "Int.", "h", "k", "l", "Mult."], stretch_columns={2, 6})
        self.diffraction_table.setMinimumHeight(300)
        layout.addWidget(self.diffraction_table, 3)
        return scroll

    def _estimated_cell_text(self, data: Mapping[str, object]) -> str:
        cell = data.get("_EstimatedCell")
        if not isinstance(cell, Mapping) or not cell:
            return ""
        parts = []
        for name in ("a", "b", "c"):
            value = self._finite_number(cell.get(name))
            if value is not None:
                parts.append(f"{name}={value:.6g} A")
        for name in ("alpha", "beta", "gamma"):
            value = self._finite_number(cell.get(name))
            if value is not None:
                parts.append(f"{name}={value:.6g} deg")
        volume = self._finite_number(cell.get("volume"))
        if volume is not None:
            parts.append(f"V={volume:.6g} A^3")
        return "; ".join(parts)

    def _cell_fit_text(self, data: Mapping[str, object]) -> str:
        peaks = self._finite_number(data.get("_CellFitPeaks"))
        initial_rms = self._finite_number(data.get("_CellFitInitialRmsDeg"))
        fitted_rms = self._finite_number(data.get("_CellFitRmsDeg"))
        if peaks is None or peaks <= 0 or initial_rms is None or fitted_rms is None:
            return ""
        return (
            f"{int(peaks)} indexed peaks; RMS {initial_rms:.4g} -> "
            f"{fitted_rms:.4g} deg"
        )

    def _finite_number(self, value: object) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def _scroll_area(self, colors: dict[str, str]) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"QScrollArea {{ background: {colors['bg']}; border: 0; }}")
        return scroll
    def _field_grid(self, rows: list[tuple[str, str]], *, target: dict[str, QLabel] | None = None) -> QGridLayout:
        target_labels = target if target is not None else self.labels
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        for row_index, (key, caption) in enumerate(rows):
            name = QLabel(caption)
            colors = self._theme_colors()
            name.setStyleSheet(f"background: transparent; color: {colors['muted']}; padding: 5px 2px; font-weight: 400;")
            value = QLabel("-")
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            colors = self._theme_colors()
            value.setStyleSheet(f"background: transparent; color: {colors['text']}; padding: 5px 4px;")
            target_labels[key] = value
            grid.addWidget(name, row_index, 0)
            grid.addWidget(value, row_index, 1)
        grid.setColumnStretch(1, 1)
        return grid

    def _sample_values(self, pattern: object | None) -> dict[str, str]:
        if pattern is None:
            return {}
        name = str(getattr(pattern, "name", "") or "")
        metadata = getattr(pattern, 'metadata', {}) or {}
        source_path = str(getattr(pattern, "source_path", "") or "")
        source_name = Path(source_path).name if source_path else ""
        wavelength = getattr(pattern, "wavelength", None)
        try:
            wavelength_text = f"{float(wavelength):.5g} A" if wavelength else ""
        except (TypeError, ValueError):
            wavelength_text = str(wavelength or "")
        x_unit = str(getattr(pattern, "x_unit", "") or "2theta")
        y_unit = str(getattr(pattern, "y_unit", "") or "intensity")
        processed_label = str(getattr(pattern, "processed_label", "") or "")
        background_removed = bool(getattr(pattern, "processed_background_removed", False))
        processing_parts: list[str] = []
        if processed_label:
            processing_parts.append(processed_label)
        if background_removed:
            processing_parts.append("background removed")
        processed_points = getattr(pattern, "processed_points", None)
        if isinstance(processed_points, list) and processed_points:
            processing_parts.append(f"{len(processed_points)} processed points")
        linked_phase_ids = getattr(pattern, "linked_phase_ids", None)
        phase_count = len(linked_phase_ids) if isinstance(linked_phase_ids, list) else 0
        return {
            "Sample Name": name,
            "Sample ID": str(metadata.get('sample_id') or ''),
            "Sample Date/time": str(metadata.get('sample_datetime') or '').replace('T', ' ', 1),
            "Sample Notes": str(getattr(pattern, 'notes', '') or ''),
            "Sample File": source_name or source_path,
            "Sample Method": "XRD",
            "Sample Wavelength": wavelength_text,
            "Sample Units": f"{x_unit} / {y_unit}",
            "Sample Processing": "; ".join(processing_parts) if processing_parts else "original",
            "Sample Phases": str(phase_count) if phase_count else "none",
        }

    def _section_title(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        label.setStyleSheet(self._section_style())
        return label

    def _section_style(self) -> str:
        colors = self._theme_colors()
        return (
            f"background: {colors['alt']}; color: {colors['text']}; border: 0; border-radius: 6px; "
            "font-weight: 700; padding: 8px;"
        )

    def _table(self, headers: list[str], stretch_columns: set[int] | None = None) -> QTableWidget:
        table = CopyableTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.verticalHeader().setDefaultSectionSize(30)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        header = table.horizontalHeader()
        header.setMinimumSectionSize(44)
        header.setStretchLastSection(False)
        self._apply_table_column_modes(table, stretch_columns)
        colors = self._theme_colors()
        table.setStyleSheet(
            f"QTableWidget {{ background: {colors['panel']}; alternate-background-color: {colors['alt']}; color: {colors['text']}; gridline-color: {colors['cell_border']}; }}"
            f"QTableWidget::item {{ color: {colors['text']}; border-bottom: 1px solid {colors['cell_border']}; border-right: 1px solid {colors['cell_border']}; }}"
            f"QTableWidget::item:selected {{ background: {colors['selected']}; color: {colors['text']}; }}"
            f"QHeaderView::section {{ background: {colors['header']}; color: {colors['muted']}; border: 0; border-bottom: 1px solid {colors['cell_border']}; border-right: 1px solid {colors['cell_border']}; padding: 8px 6px; }}"
        )
        return table

    def _apply_table_column_modes(self, table: QTableWidget, stretch_columns: set[int] | None = None) -> None:
        columns = table.columnCount()
        stretch = set(stretch_columns or {columns - 1})
        header = table.horizontalHeader()
        for column in range(columns):
            mode = QHeaderView.ResizeMode.Stretch if column in stretch else QHeaderView.ResizeMode.ResizeToContents
            header.setSectionResizeMode(column, mode)

    def _theme_colors(self) -> dict[str, str]:
        return theme_colors(is_dark_theme(self))

    def _set_table_rows(self, table: QTableWidget | None, rows) -> None:
        if table is None:
            return
        table_rows = rows if isinstance(rows, list) else []
        table.setRowCount(len(table_rows))
        for row_index, row in enumerate(table_rows):
            values = row if isinstance(row, (list, tuple)) else []
            for col_index, value in enumerate(values[: table.columnCount()]):
                table.setItem(row_index, col_index, QTableWidgetItem(str(value)))
        header = table.horizontalHeader()
        for column in range(table.columnCount()):
            if header.sectionResizeMode(column) == QHeaderView.ResizeMode.ResizeToContents:
                table.resizeColumnToContents(column)

    def _quality_text(self, candidate: Mapping[str, object]) -> str:
        source = str(candidate.get("Source", "") or candidate.get("Qual.", "") or "")
        if source == "RRUFF":
            return "measured reference"
        if source:
            return f"{source} entry"
        return ""

    def _split_notes(self, candidate: Mapping[str, object]) -> tuple[str, str]:
        notes = str(candidate.get("Notes", "") or "").strip()
        if not notes:
            return "", ""
        normalized = notes.replace("\r", "\n")
        lines = [line.strip() for line in normalized.split("\n") if line.strip()]
        remarks: list[str] = []
        publication: list[str] = []
        remark_markers = ("sample", "temperature", "pressure", "condition", "measured", "anneal", "synthesis")
        for line in lines:
            clean = line.strip(" ;")
            lower = clean.lower()
            is_remark = line.startswith(";") or any(marker in lower for marker in remark_markers)
            if is_remark and not publication:
                remarks.append(clean)
            else:
                publication.append(clean)
        if not publication and remarks:
            return "", "\n".join(remarks)
        return "\n".join(publication), "\n".join(remarks)

    def _publication_text(self, candidate: Mapping[str, object]) -> str:
        publication, _remarks = self._split_notes(candidate)
        return publication

    def _remarks_text(self, candidate: Mapping[str, object]) -> str:
        _publication, remarks = self._split_notes(candidate)
        return remarks

    def _links_html(self, candidate: Mapping[str, object]) -> str:
        links = []
        source = str(candidate.get("Source", "") or candidate.get("Qual.", "") or "")
        entry = str(candidate.get("Entry", "") or "")
        notes = str(candidate.get("Notes", "") or "")
        explicit_doi = str(candidate.get("DOI", "") or "")

        if source == "COD" and entry:
            url = escape(f"{self.cod_base_url()}/{quote(entry, safe='')}", quote=True)
            links.append(f'<a href="{url}.html">COD {escape(entry)}</a>')
            links.append(f'<a href="{url}.cif">CIF</a>')
        elif source == "MP" and entry:
            links.append(f'<a href="https://materialsproject.org/materials/{entry}">Materials Project {entry}</a>')
        elif source == "RRUFF" and entry:
            links.append(f'<a href="https://rruff.info/{entry}">RRUFF {entry}</a>')

        doi = explicit_doi or extract_doi(" ".join([entry, notes]))
        if doi:
            links.append(f'<a href="https://doi.org/{doi}">DOI {doi}</a>')

        return " &nbsp; ".join(links)
