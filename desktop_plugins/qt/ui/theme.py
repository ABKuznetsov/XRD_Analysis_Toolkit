from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget


from ..interface_model.palette import palette, BRAND_ACCENT, BRAND_ACCENT_BORDER


def is_dark_theme(widget: QWidget) -> bool:
    app = QApplication.instance()
    native = app.palette() if app is not None else widget.palette()
    return native.color(QPalette.ColorRole.Window).lightness() < 128


def theme_colors(dark=False, widget=None):
    if widget is not None:
        dark = getattr(widget.window(), "dark", is_dark_theme(widget))
    return palette(dark)


def _asset(name: str) -> str:
    from .. import ui
    return (Path(ui.__file__).parent / "assets" / name).resolve().as_posix()


def colored_hover_background(color: str) -> str:
    return QColor(color).darker(120).name()


def apply_window_theme(window, dark):
    """Provide fallback brushes for native controls without changing the OS palette."""
    colors = palette(dark)
    brushes = QPalette(QApplication.palette())
    for role, name in (
        ("Window", "bg"), ("Base", "input"), ("AlternateBase", "alt"),
        ("Button", "button"), ("ButtonText", "text"), ("WindowText", "text"),
        ("Text", "text"), ("Highlight", "selected"), ("HighlightedText", "text"),
        ("PlaceholderText", "muted"), ("ToolTipBase", "panel"), ("ToolTipText", "text"),
    ):
        brushes.setColor(getattr(QPalette.ColorRole, role), QColor(colors[name]))
    for role in (QPalette.ButtonText, QPalette.WindowText, QPalette.Text):
        brushes.setColor(QPalette.Disabled, role, QColor(colors["muted"]))
    window.setPalette(brushes)
    window.setStyleSheet(window_style(dark, window.controller.host.preferences))


def window_style(dark: bool = False, prefs=None) -> str:
    colors = theme_colors(dark)
    caret = _asset("chevron-light.svg" if dark else "chevron-dark.svg")
    up_caret = _asset("chevron-up-light.svg" if dark else "chevron-up-dark.svg")
    tick = _asset("check.svg")
    partial = _asset("partial.svg")
    accent_hover = colored_hover_background(BRAND_ACCENT)
    text = round(13 * getattr(prefs, "text_scale", 100) / 100)
    button = round(13 * getattr(prefs, "button_scale", 100) / 100)
    table = round(13 * getattr(prefs, "table_scale", 100) / 100)
    header = round(12 * getattr(prefs, "table_scale", 100) / 100)
    return f"""
        QMainWindow, QDialog {{ background: {colors['bg']}; color: {colors['text']}; }}
        QWidget {{ font-size: {text}px; }}
        QPushButton, QToolButton {{ font-size: {button}px; }}
        QTableView {{ font-size: {table}px; }}
        QHeaderView, QHeaderView::section {{ font-size: {header}px; }}
        QStatusBar, QToolBar, QMenuBar {{ background: {colors['bg']}; }}
        QMenu, QComboBox QAbstractItemView, QListWidget, QWidget#elementPanel, QFrame#card {{
            background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']};
        }}
        QMenu::item {{ color: {colors['text']}; padding: 6px 24px 6px 28px; }}
        QMenu::indicator:checked {{ background: {BRAND_ACCENT}; image: url("{tick}"); border-radius: 3px; }}
        QMenu::indicator:unchecked {{ background: {colors['input']}; border: 1px solid {colors['muted']}; border-radius: 3px; }}
        QMenu::item:selected, QListWidget::item:selected {{ background: {colors['selected']}; }}
        QMenu::item:disabled {{ color: {colors['muted']}; }}
        QSplitter::handle:disabled {{ background: transparent; }}
        QSplitter::handle:enabled {{ background: {colors['border']}; }}
        QSplitter::handle:hover:enabled {{ background: #22aa8b; }}
        QWidget {{ color: {colors['text']}; }}
        QLabel {{ background: transparent; }}
        QLabel[uiRole="sectionTitle"] {{ color: {colors['text']}; font-weight: 600; padding: 4px 0; }}
        QLabel[uiRole="muted"], QLabel#processingPlaceholder {{ color: {colors['muted']}; }}
        QGroupBox[databaseGroup="true"] {{
            background: {colors['panel']}; border: 1px solid {colors['border']}; border-radius: 7px;
            margin-top: 9px; padding-top: 4px; font-weight: 600;
        }}
        QGroupBox[databaseGroup="true"]::title {{
            subcontrol-origin: margin; subcontrol-position: top left; left: 8px; padding: 0 4px;
            color: {colors['text']};
        }}
        QFrame[databaseGroup="true"] {{
            background: {colors['panel']}; border: 1px solid {colors['border']}; border-radius: 8px;
        }}
        QScrollArea, QScrollArea > QWidget#qt_scrollarea_viewport, QWidget#settingsPage {{
            background: {colors['bg']}; border: 0;
        }}
        QDialogButtonBox, QCheckBox, QRadioButton {{ background: transparent; }}
        QRadioButton::indicator {{ width: 13px; height: 13px; border-radius: 7px;
                                   background: {colors['input']}; border: 1px solid {colors['muted']}; }}
        QRadioButton::indicator:checked {{ background: {BRAND_ACCENT}; border-color: {BRAND_ACCENT_BORDER}; image: url("{tick}"); }}
        QProgressBar {{ border: 1px solid {colors['border']}; background: {colors['panel']}; text-align: center; }}
        QProgressBar::chunk {{ background: {BRAND_ACCENT}; }}
        QScrollArea[databaseScroll="true"] {{ background: {colors['bg']}; border: none; }}
        QWidget#databaseScrollBody {{ background: {colors['bg']}; }}
        QScrollArea#processingScroll {{ background: {colors['panel']}; border: none; }}
        QWidget#processingViewport, QWidget#processingBody {{ background: {colors['panel']}; }}
        QWidget#projectSidebar {{
            background: {colors['panel']}; border: 1px solid {colors['border']}; border-radius: 9px;
        }}
        QWidget#plotControlBar QPushButton:checked {{ background: {colors['selected']}; border: 1px solid #2c6492; }}
        QWidget#plotControlBar {{ background: {colors['panel']}; border: 1px solid {colors['border']}; border-radius: 8px; }}
        QLabel#cursorReadout {{ background: {colors['input']}; color: {colors['muted']}; border: 0; border-radius: 5px; padding: 4px 7px; font-size: 12px; }}
        QTabWidget::pane {{ background: {colors['panel']}; border: 1px solid {colors['border']}; border-radius: 8px; }}
        QTabBar::tab {{ background: transparent; color: {colors['muted']}; border: 0; border-bottom: 2px solid transparent; padding: 9px 12px; margin-right: 2px; }}
        QTabBar::tab:selected {{ background: {colors['panel']}; color: {colors['text']}; border-bottom: 2px solid #22aa8b; font-weight: 600; }}
        QTabBar::tab:hover:!selected {{ background: {colors['hover']}; color: {colors['text']}; }}
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit {{
            background: {colors['input']}; color: {colors['text']}; border: 1px solid {colors['border']}; border-radius: 6px; min-height: 24px; padding: 3px 8px; selection-background-color: {colors['selected']};
        }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QDateTimeEdit:disabled {{ color: {colors['muted']}; background: {colors['bg']}; }}
        QComboBox {{ padding-right: 23px; }}
        QComboBox::drop-down {{ width: 21px; border: 0; }}
        QComboBox::down-arrow {{ image: url("{caret}"); width: 11px; height: 11px; }}
        QSpinBox, QDoubleSpinBox, QDateTimeEdit {{ padding-right: 27px; }}
        QSpinBox::up-button, QDoubleSpinBox::up-button, QDateTimeEdit::up-button {{ subcontrol-origin: border; subcontrol-position: top right; width: 22px; border-left: 1px solid {colors['border']}; border-bottom: 1px solid {colors['border']}; border-top-right-radius: 5px; background: {colors['alt']}; }}
        QSpinBox::down-button, QDoubleSpinBox::down-button, QDateTimeEdit::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right; width: 22px; border-left: 1px solid {colors['border']}; border-bottom-right-radius: 5px; background: {colors['alt']}; }}
        QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QDateTimeEdit::up-arrow {{ image: url("{up_caret}"); width: 10px; height: 10px; }}
        QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QDateTimeEdit::down-arrow {{ image: url("{caret}"); width: 10px; height: 10px; }}
        QPushButton, QToolButton {{ background: {colors['button']}; color: {colors['text']}; border: 1px solid {colors['button_border']}; border-radius: 6px; padding: 6px 10px; font-weight: 500; }}
        QPushButton:hover:enabled, QToolButton:hover:enabled {{ background: {colors['button_hover']}; border-color: {BRAND_ACCENT_BORDER}; }}
        QPushButton:pressed, QToolButton:pressed {{ background: {colors['button_pressed']}; }}
        QPushButton:focus, QToolButton:focus, QLineEdit:focus, QComboBox:focus {{ border-color: {BRAND_ACCENT_BORDER}; }}
        QPushButton:disabled, QToolButton:disabled {{ color: {colors['muted']}; background: {colors['panel'] if dark else colors['bg']}; border-color: {colors['border']}; }}
        QToolButton[databaseHelp="true"] {{ padding: 0; }}
        QPushButton[databaseAction="emphasis"]:enabled {{
            background: {colors['button_emphasis']}; border-color: {colors['button_emphasis_border']}; font-weight: 600;
        }}
        QPushButton[databaseAction="emphasis"]:hover:enabled {{
            background: {colors['button_emphasis_hover']}; border-color: {BRAND_ACCENT_BORDER};
        }}
        QPushButton[databaseAction="clear"]:enabled {{ border-color: {colors['button_emphasis_border']}; }}
        QToolButton[plotToggle="true"]:checked {{ background: {colors['selected']}; border-color: {BRAND_ACCENT_BORDER}; }}
        QToolButton[plotToggle="true"]:checked:hover:enabled {{ background: {colored_hover_background(colors['selected'])}; border-color: {BRAND_ACCENT_BORDER}; }}
        QPushButton[uiRole="primary"] {{ background: {BRAND_ACCENT}; color: #ffffff; border-color: {BRAND_ACCENT_BORDER}; font-weight: 600; }}
        QPushButton[uiRole="primary"]:hover:enabled {{ background: {accent_hover}; color: #ffffff; border-color: {BRAND_ACCENT_BORDER}; }}
        QPushButton[uiRole="primary"]:disabled {{ background: {colors['header']}; color: {colors['muted']}; border-color: {colors['border']}; }}
        QCheckBox {{ spacing: 6px; padding: 2px 0; }}
        QCheckBox::indicator, QTreeView::indicator {{ width: 14px; height: 14px; border: 1px solid {colors['muted']}; border-radius: 4px; background: {colors['input']}; }}
        QCheckBox::indicator:checked, QTreeView::indicator:checked {{ background: {BRAND_ACCENT}; border-color: {BRAND_ACCENT_BORDER}; image: url("{tick}"); }}
        QCheckBox::indicator:indeterminate, QTreeView::indicator:indeterminate {{ background: {BRAND_ACCENT}; border-color: {BRAND_ACCENT_BORDER}; image: url("{partial}"); }}
        QCheckBox::indicator:hover {{ border-color: {BRAND_ACCENT_BORDER}; }}
        QCheckBox:disabled {{ color: {colors['muted']}; }}
        QSlider::groove:horizontal {{ height: 4px; background: {colors['border']}; border-radius: 2px; }}
        QSlider::sub-page:horizontal {{ background: {BRAND_ACCENT}; border-radius: 2px; }}
        QSlider::handle:horizontal {{ width: 14px; margin: -5px 0; background: {BRAND_ACCENT_BORDER}; border: 1px solid {BRAND_ACCENT}; border-radius: 7px; }}
        QTreeWidget, QTableView, QTableWidget, QTextEdit, QPlainTextEdit {{
            background: {colors['panel']}; alternate-background-color: {colors['alt']}; color: {colors['text']};
            border: 1px solid {colors['border']}; border-radius: 7px; gridline-color: {colors['cell_border']}; selection-background-color: {colors['selected']}; outline: 0;
        }}
        QTreeWidget#projectTree {{ border: 0; background: transparent; }}
        QTreeWidget::item {{ padding: 5px 3px; }}
        QTableView::item, QTableWidget::item {{ padding: 5px 7px; border-bottom: 1px solid {colors['cell_border']}; border-right: 1px solid {colors['cell_border']}; }}
        QTreeWidget::item:selected, QTableView::item:selected, QTableWidget::item:selected {{ background: {colors['selected']}; color: {colors['text']}; }}
        QHeaderView {{ background: {colors['header']}; }}
        QHeaderView::section {{ background: {colors['header']}; color: {colors['muted']}; border: 0; border-bottom: 1px solid {colors['cell_border']}; border-right: 1px solid {colors['cell_border']}; padding: 8px 7px; font-weight: 600; }}
        QTableCornerButton::section {{ background: {colors['header']}; border: 0; }}

        QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 0; }}
        QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 0 2px; }}
        QScrollBar::handle {{ background: {colors['border']}; border-radius: 4px; min-height: 24px; min-width: 24px; }}
        QScrollBar::handle:hover {{ background: {colors['muted']}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        QMenu {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; padding: 5px; }}
        QMenu::item {{ padding: 7px 22px; border-radius: 4px; }}
        QMenu::item:selected {{ background: {colors['selected']}; }}
        QMenu::item:disabled {{ color: {colors['muted']}; }}
        QToolTip {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; padding: 5px; opacity: 255; }}
    """
