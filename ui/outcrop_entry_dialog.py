# -*- coding: utf-8 -*-
"""The dialog shown after each map click: kind, label, attitude and elevation.

Laid out like GeoTrail's outcrop entry: choices are buttons, the attitude has three
input modes (Japanese N-E/W, right-hand rule, dip direction) plus free text, the dip has
0° / 90° shortcuts, and the dip direction offers only the two sides that fit the strike.
"""

from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.attitude import dip_direction_choices
from ..core.boundary_rows import KIND_ATTITUDE, KIND_BOUNDARY, KIND_TEXT
from ..core.outcrop_entry import (
    MODE_DIPDIR,
    MODE_JP,
    MODE_RHR,
    MODE_TEXT,
    build_entry,
    compose_attitude,
    describe_attitude,
    unique_labels,
)
from .theme import mark_hint, mark_primary, mark_status

Z_MIN, Z_MAX = -1000.0, 9000.0
MAX_CHIPS = 8
MODES = (
    (MODE_JP, "走向 N○E/W"),
    (MODE_RHR, "右手系 0–360°"),
    (MODE_DIPDIR, "傾斜方位／傾斜"),
    (MODE_TEXT, "まとめて入力"),
)
KIND_HINTS = {
    KIND_ATTITUDE: ("A", "姿勢は走向・傾斜が必須です。"),
    KIND_BOUNDARY: ("A/B", "境界は位置だけでもかまいません（走向・傾斜は空でも可）。"),
}


def clear_layout(layout):
    """Remove every widget from ``layout`` (hidden at once, so none is painted twice)."""
    while layout.count():
        widget = layout.takeAt(0).widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()


def chip(text, parent, checked=False):
    """A small checkable button (a "chip"); shown at once, also when added after the dialog opened."""
    button = QPushButton(text, parent)
    button.setCheckable(True)
    button.setChecked(checked)
    button.show()
    return button


def chip_group(texts, parent, on_change=None):
    """Exclusive chips in a row: ``(layout, {key: button}, group)``; ``texts`` is ``[(key, text)]``."""
    row, group, buttons = QHBoxLayout(), QButtonGroup(parent), {}
    group.setExclusive(True)
    for key, text in texts:
        buttons[key] = chip(text, parent)
        group.addButton(buttons[key])
        row.addWidget(buttons[key])
    row.addStretch(1)
    if on_change is not None:
        group.buttonClicked.connect(on_change)
    return row, buttons, group


class OutcropEntryDialog(QDialog):
    """Ask for one outcrop. ``entry`` holds the checked values after ``exec_()`` accepts.

    Args:
        memory: ``EntryMemory`` with the last kind, label and attitude mode.
        labels: Labels already in the table (offered as buttons).
        z: Elevation from the DEM, or None when the DEM is blank here.
        where: The clicked position as text.
    """

    def __init__(self, parent, memory, labels, z, where):
        super().__init__(parent)
        self.setWindowTitle("露頭を追加")
        self.setMinimumWidth(400)
        self.entry = None
        self.memory = memory
        self._labels = labels
        self._z_from_dem = z is not None

        column = QVBoxLayout(self)
        position = QLabel(f"位置  {where}", self)
        mark_hint(position)
        column.addWidget(position)
        column.addLayout(self._kind_row(memory.kind))
        column.addLayout(self._label_block(memory.label))
        column.addLayout(self._attitude_block(memory.mode))
        column.addLayout(self._elevation_row(z))
        self.error = QLabel(self)
        self.error.setWordWrap(True)
        mark_status(self.error)
        self.error.hide()
        column.addWidget(self.error)
        column.addWidget(self._buttons())
        self._on_kind_changed()
        self._focus_first_field()

    # -- kind and label -------------------------------------------------------
    def _kind_row(self, kind):
        row, self.kind_buttons, _ = chip_group(
            [(key, KIND_TEXT[key]) for key in (KIND_ATTITUDE, KIND_BOUNDARY)], self, self._on_kind_changed
        )
        row.insertWidget(0, QLabel("種別", self))
        self.kind_buttons.get(kind, self.kind_buttons[KIND_ATTITUDE]).setChecked(True)
        return row

    def _label_block(self, last):
        block, row = QVBoxLayout(), QHBoxLayout()
        row.addWidget(QLabel("区分", self))
        self.label = QComboBox(self)
        self.label.setEditable(True)
        self.label.addItems(unique_labels(self._labels, last))
        self.label.setCurrentText(last)
        row.addWidget(self.label, 1)
        block.addLayout(row)
        self.chips = QHBoxLayout()
        block.addLayout(self.chips)
        return block

    def _kind(self):
        return KIND_BOUNDARY if self.kind_buttons[KIND_BOUNDARY].isChecked() else KIND_ATTITUDE

    def _on_kind_changed(self, *_):
        kind = self._kind()
        if hasattr(self, "error"):
            self.error.hide()
        self.label.lineEdit().setPlaceholderText(f"例: {KIND_HINTS[kind][0]}")
        text = self.label.currentText().strip()
        if text and ("/" in text) != (kind == KIND_BOUNDARY):
            self.label.setCurrentText("")  # "A" is not a boundary label, "A/B" is not a unit
        clear_layout(self.chips)
        fitting = [x for x in unique_labels(self._labels) if ("/" in x) == (kind == KIND_BOUNDARY)]
        for text in fitting[:MAX_CHIPS]:
            button = QPushButton(text, self)
            button.clicked.connect(lambda _checked, t=text: self.label.setCurrentText(t))
            self.chips.addWidget(button)
            button.show()
        self.chips.addStretch(1)
        if hasattr(self, "reading"):
            self._show_reading()

    # -- attitude ------------------------------------------------------------
    def _attitude_block(self, mode):
        block = QVBoxLayout()
        row, self.mode_buttons, _ = chip_group(MODES, self, self._on_mode_changed)
        row.insertWidget(0, QLabel("向き", self))
        block.addLayout(row)
        self.pages = QStackedWidget(self)
        self._jp_page(), self._rhr_page(), self._dipdir_page(), self._text_page()
        block.addWidget(self.pages)
        self.reading = QLabel(self)
        self.reading.setWordWrap(True)
        mark_hint(self.reading)
        block.addWidget(self.reading)
        self.mode_buttons.get(mode, self.mode_buttons[MODE_JP]).setChecked(True)
        self._on_mode_changed()
        return block

    def _field(self, placeholder, width=70):
        edit = QLineEdit(self)
        edit.setPlaceholderText(placeholder)
        edit.setMaximumWidth(width)
        edit.textChanged.connect(self._on_attitude_edited)
        return edit

    def _page(self, mode):
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.pages.addWidget(page)
        setattr(self, f"_page_{mode}", self.pages.count() - 1)
        return layout

    def _dip_row(self, layout):
        """The dip field with its 0° / 90° shortcuts; returns the field."""
        row, dip = QHBoxLayout(), self._field("0–90")
        row.addWidget(QLabel("傾斜", self))
        row.addWidget(dip)
        for text in ("0", "90"):
            button = QPushButton(f"{text}°", self)
            button.clicked.connect(lambda _c, t=text: dip.setText(t))
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        return dip

    def _jp_page(self):
        layout = self._page(MODE_JP)
        row = QHBoxLayout()
        row.addWidget(QLabel("N", self))
        self.jp_angle = self._field("0–90")
        row.addWidget(self.jp_angle)
        sides, self.jp_sides, _ = chip_group([("E", "E"), ("W", "W")], self, self._on_attitude_edited)
        self.jp_sides["E"].setChecked(True)
        row.addLayout(sides)
        layout.addLayout(row)
        self.jp_dip = self._dip_row(layout)
        self.jp_dirs = QHBoxLayout()
        layout.addLayout(self.jp_dirs)
        self.jp_direction = ""
        self._rebuild_directions()

    def _rhr_page(self):
        layout = self._page(MODE_RHR)
        row = QHBoxLayout()
        row.addWidget(QLabel("走向", self))
        self.rhr_strike = self._field("0–360")
        row.addWidget(self.rhr_strike)
        row.addStretch(1)
        layout.addLayout(row)
        self.rhr_dip = self._dip_row(layout)

    def _dipdir_page(self):
        layout = self._page(MODE_DIPDIR)
        row = QHBoxLayout()
        row.addWidget(QLabel("傾斜方位", self))
        self.dd_azimuth = self._field("0–360")
        row.addWidget(self.dd_azimuth)
        row.addStretch(1)
        layout.addLayout(row)
        self.dd_dip = self._dip_row(layout)

    def _text_page(self):
        layout = self._page(MODE_TEXT)
        self.text_edit = QLineEdit(self)
        self.text_edit.setPlaceholderText("N30E 50W　または　30/50")
        self.text_edit.textChanged.connect(self._on_attitude_edited)
        layout.addWidget(self.text_edit)

    def _mode(self):
        return next((key for key, button in self.mode_buttons.items() if button.isChecked()), MODE_JP)

    def _on_mode_changed(self, *_):
        self.pages.setCurrentIndex(getattr(self, f"_page_{self._mode()}"))
        self._on_attitude_edited()

    def _on_attitude_edited(self, *_):
        if hasattr(self, "error"):
            self.error.hide()
        if self._mode() == MODE_JP:
            self._rebuild_directions()
        self._show_reading()

    def _jp_side(self):
        return "W" if self.jp_sides["W"].isChecked() else "E"

    def _rebuild_directions(self):
        """The dip direction row: the two sides that fit the strike, or a hint until it is typed."""
        clear_layout(self.jp_dirs)
        try:
            choices = dip_direction_choices(float(self.jp_angle.text()), self._jp_side())
        except ValueError:
            choices = []
        if self.jp_direction not in choices:
            self.jp_direction = ""
        self._add_direction_widget(QLabel("傾斜方向", self))
        for text in choices:
            button = chip(text, self, text == self.jp_direction)
            button.clicked.connect(lambda _c, t=text: self._choose_direction(t))
            self._add_direction_widget(button)
        if not choices:
            hint = QLabel("走向（0–90）を入れると選べます", self)
            mark_hint(hint)
            self._add_direction_widget(hint)
        self.jp_dirs.addStretch(1)

    def _add_direction_widget(self, widget):
        self.jp_dirs.addWidget(widget)
        widget.show()

    def _choose_direction(self, direction):
        self.jp_direction = direction
        self._rebuild_directions()
        self._show_reading()

    def _values(self):
        return {
            "angle": self.jp_angle.text(), "side": self._jp_side(), "dip": self._current_dip(),
            "direction": self.jp_direction, "strike": self.rhr_strike.text(),
            "azimuth": self.dd_azimuth.text(), "text": self.text_edit.text(),
        }

    def _current_dip(self):
        edit = {MODE_JP: self.jp_dip, MODE_RHR: self.rhr_dip, MODE_DIPDIR: self.dd_dip}.get(self._mode())
        return "" if edit is None else edit.text()

    def _attitude_text(self):
        return compose_attitude(self._mode(), self._values())

    def _show_reading(self, *_):
        try:
            text = self._attitude_text()
        except ValueError as exc:
            self.reading.setText(str(exc))
            return
        if not text:
            self.reading.setText(KIND_HINTS[self._kind()][1])
            return
        ok, message = describe_attitude(text)
        self.reading.setText(("読み取り: " if ok else "読み取れません: ") + message)

    def _focus_first_field(self):
        {MODE_JP: self.jp_angle, MODE_RHR: self.rhr_strike, MODE_DIPDIR: self.dd_azimuth,
         MODE_TEXT: self.text_edit}[self._mode()].setFocus()

    # -- elevation and buttons -------------------------------------------------
    def _elevation_row(self, z):
        row = QHBoxLayout()
        row.addWidget(QLabel("標高", self))
        self.z = QDoubleSpinBox(self)
        self.z.setRange(Z_MIN, Z_MAX)
        self.z.setDecimals(2)
        self.z.setSuffix(" m")
        if self._z_from_dem:
            self.z.setValue(z)
            self.z.setReadOnly(True)
            self.z.setButtonSymbols(QDoubleSpinBox.NoButtons)
            note = QLabel("DEM の値", self)
        else:
            self.z.setSpecialValueText("入力してください")
            self.z.setValue(Z_MIN)
            note = QLabel("DEM が空白: 標高を入力", self)
            note.setToolTip("Tab 1 の空白補間を実行するか、標高を入力してください。")
        note.setWordWrap(True)
        mark_hint(note)
        row.addWidget(self.z)
        row.addWidget(note, 1)
        return row

    def _buttons(self):
        buttons = QDialogButtonBox(self)
        add = buttons.addButton("追加して次へ", QDialogButtonBox.AcceptRole)
        add.setDefault(True)
        mark_primary(add)
        buttons.addButton("この点をやめる", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        return buttons

    def _show_refusal(self, message):
        """Say why the point is refused, once: the reading line may already say it."""
        if message in self.reading.text():
            self.error.hide()
            return
        self.error.setText(message)
        self.error.show()

    def _accept(self):
        z = self.z.value() if self._z_from_dem or self.z.value() > Z_MIN else None
        try:
            self.entry = build_entry(self._kind(), self.label.currentText(), self._attitude_text(), z)
        except ValueError as exc:
            self._show_refusal(str(exc))
            return
        self.memory.mode = self._mode()
        self.accept()
