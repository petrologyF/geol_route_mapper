# -*- coding: utf-8 -*-
"""One stylesheet for the dock: neutral, hairline borders, one radius, 8 px rhythm.

Colours come from the active Qt palette, so the QGIS light and dark themes both work.
Hierarchy is carried by tone (text vs. mid-tone text) and weight up to 600, not by hue.
Hue is kept for data (map colours) and errors only.
"""

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QGroupBox, QScrollArea
from qgis.gui import QgsCollapsibleGroupBox

from .icons import icon

UNIT = 8  # px; every padding, margin and gap is a multiple of this (4 px for dense controls)
RADIUS = 4  # px; the only corner radius
HAIRLINE = "1px solid palette(mid)"

PRIMARY_BUTTON_NAME = "primaryButton"
HINT_NAME = "hint"
STATUS_NAME = "statusBar"
DISCLOSURE_NAME = "disclosureButton"  # not every QToolButton: collapsible boxes use one for their arrow
ERROR_FIELD_STYLE = "border: 1px solid #D32F2F;"  # the one hue of the dock: an input to fix

DOCK_STYLE = f"""
QTabWidget::pane {{
    border: {HAIRLINE};
    border-radius: {RADIUS}px;
    top: -1px;
}}
QTabBar::tab {{
    padding: {UNIT // 2}px {UNIT // 2}px;
    border: 1px solid transparent;
    border-bottom: none;
    color: palette(placeholder-text);
}}
QTabBar::tab:selected {{
    color: palette(window-text);
    border: {HAIRLINE};
    border-bottom: none;
    border-top-left-radius: {RADIUS}px;
    border-top-right-radius: {RADIUS}px;
    background: palette(window);
}}
QTabBar::tab:hover:!selected {{
    color: palette(window-text);
}}
QGroupBox {{
    border: {HAIRLINE};
    border-radius: {RADIUS}px;
    margin-top: {UNIT * 2}px;
    padding: {UNIT}px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: {UNIT}px;
    padding: 0 {UNIT // 2}px;
    font-weight: 600;
}}
QPushButton {{
    border: {HAIRLINE};
    border-radius: {RADIUS}px;
    padding: {UNIT // 2}px {UNIT * 2}px;
    background: palette(button);
}}
QPushButton:hover {{
    border-color: palette(window-text);
}}
QPushButton:focus {{
    border-color: palette(highlight);
}}
QPushButton:disabled {{
    color: palette(placeholder-text);
}}
QPushButton:checked {{
    border-color: palette(window-text);
    font-weight: 600;
}}
QPushButton[kind="icon"] {{
    padding: {UNIT // 2}px {UNIT}px;
}}
QToolButton#{DISCLOSURE_NAME} {{
    border: {HAIRLINE};
    border-radius: {RADIUS}px;
    padding: {UNIT // 2}px {UNIT}px;
    background: palette(button);
}}
QToolButton#{DISCLOSURE_NAME}:hover {{
    border-color: palette(window-text);
}}
QToolButton#{DISCLOSURE_NAME}:focus {{
    border-color: palette(highlight);
}}
QToolButton#{DISCLOSURE_NAME}:checked {{
    border-color: palette(window-text);
}}
QPushButton#{PRIMARY_BUTTON_NAME} {{
    background: palette(window-text);
    color: palette(window);
    border-color: palette(window-text);
    font-weight: 600;
    padding: {UNIT}px {UNIT * 2}px;
}}
QPushButton#{PRIMARY_BUTTON_NAME}:hover, QPushButton#{PRIMARY_BUTTON_NAME}:focus {{
    border-color: palette(highlight);
}}
QPushButton#{PRIMARY_BUTTON_NAME}:disabled {{
    background: palette(mid);
    color: palette(window);
}}
QLabel#{HINT_NAME} {{
    color: palette(placeholder-text);
}}
QLabel#{STATUS_NAME} {{
    border: {HAIRLINE};
    border-radius: {RADIUS}px;
    padding: {UNIT // 2}px {UNIT}px;
}}
QTableView {{
    border: {HAIRLINE};
    border-radius: {RADIUS}px;
    gridline-color: palette(midlight);
}}
QHeaderView::section {{
    border: none;
    border-bottom: {HAIRLINE};
    padding: {UNIT // 2}px {UNIT}px;
    font-weight: 600;
}}
"""


def apply_theme(root):
    """Style the dock and everything inside it."""
    root.setStyleSheet(DOCK_STYLE)


def set_error(widget, has_error):
    """Outline an input that has to be fixed, or remove the outline."""
    widget.setStyleSheet(ERROR_FIELD_STYLE if has_error else "")


def compact(root):
    """Half-step margins inside scroll areas and group boxes: the dock is narrow."""
    half = UNIT // 2
    boxes = [area.widget() for area in root.findChildren(QScrollArea)] + [
        box for box in root.findChildren(QGroupBox)
        if not isinstance(box, QgsCollapsibleGroupBox)  # it keeps its own title layout
    ]
    for box in boxes:
        if box is not None and box.layout() is not None:
            box.layout().setContentsMargins(half, half, half, half)


def icon_button(button, icon_name, name, tip=""):
    """Turn ``button`` into an icon; ``name`` stays in the hover text and for screen readers."""
    button.setText("")
    button.setIcon(icon(icon_name))
    button.setToolTip(f"{name}\n{tip}" if tip else name)
    button.setAccessibleName(name)
    button.setProperty("kind", "icon")
    return button


def mark_primary(button):
    """Make ``button`` the main action of its tab (solid ink on paper)."""
    button.setObjectName(PRIMARY_BUTTON_NAME)
    button.setCursor(Qt.PointingHandCursor)


def mark_hint(label):
    """Secondary text: same size, muted tone."""
    label.setObjectName(HINT_NAME)
    label.setWordWrap(True)


def mark_status(label):
    """A one-line state box with a hairline border."""
    label.setObjectName(STATUS_NAME)
