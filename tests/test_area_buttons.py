# -*- coding: utf-8 -*-
"""The survey area buttons sit in two rows next to the list, so the dock stays narrow."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_survey_areas import _AreaCase  # noqa: E402  (starts QGIS)

from qgis.PyQt.QtWidgets import QGridLayout, QPushButton  # noqa: E402


def _grid_of(dock, button):
    """The grid layout in ``dock`` that holds ``button``, or None."""
    for layout in dock.widget().findChildren(QGridLayout):
        if layout.indexOf(button) >= 0:
            return layout
    return None


class TestAreaButtons(_AreaCase):
    def test_the_four_buttons_are_two_by_two(self):
        buttons = {b.text(): b for b in self.dock.widget().findChildren(QPushButton)}
        grid = _grid_of(self.dock, buttons["登録"])
        self.assertIsNotNone(grid)
        place = {}
        for text in ("登録", "削除", "取込", "出力"):
            row, column, _, _ = grid.getItemPosition(grid.indexOf(buttons[text]))
            place[text] = (row, column)
        self.assertEqual(
            place, {"登録": (0, 0), "削除": (0, 1), "取込": (1, 0), "出力": (1, 1)}
        )


if __name__ == "__main__":
    unittest.main()
