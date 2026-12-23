# -*- coding: utf-8 -*-
"""The dock stays narrow enough for a laptop screen and never needs to scroll sideways."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_asset_features  # noqa: E402,F401  (starts QGIS, sets sys.path)
from test_composition import CompositionCase  # noqa: E402

from qgis.gui import QgsCollapsibleGroupBox  # noqa: E402
from qgis.PyQt.QtWidgets import QApplication, QScrollArea  # noqa: E402

MAX_WIDTH = 405
NARROW_WIDTH = 360


class DockWidthTest(CompositionCase):
    def test_dock_and_every_page_fit(self):
        dock = self.dock
        panel = dock.widget()
        self.assertLessEqual(dock.minimumSizeHint().width(), MAX_WIDTH)
        panel.setParent(None)  # size the panel itself; a dock in the test has no window to resize it
        self.addCleanup(dock.setWidget, panel)
        panel.resize(NARROW_WIDTH, 900)
        panel.show()
        QApplication.processEvents()
        self.assertLessEqual(dock.tabs.tabBar().sizeHint().width(), NARROW_WIDTH - 16)  # no tab scroll arrows
        for tab in range(dock.tabs.count()):
            dock.tabs.setCurrentIndex(tab)
            for choice in range(dock.ex_format.count()) if tab == 2 else [None]:
                if choice is not None:
                    dock.ex_format.setCurrentIndex(choice)
                dock.im_toggle_btn.setChecked(tab == 1)  # the import panel is the widest state
                QApplication.processEvents()
                self.assertEqual(panel.width(), NARROW_WIDTH, (tab, choice))
                for scroll in dock.tabs.widget(tab).findChildren(QScrollArea):
                    if scroll.isVisible():
                        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0, (tab, choice))

    def test_everything_opened_still_fits(self):
        dock = self.dock
        panel = dock.widget()
        panel.setParent(None)
        self.addCleanup(dock.setWidget, panel)
        panel.resize(NARROW_WIDTH, 900)
        panel.show()
        dock.tabs.setCurrentIndex(1)
        for box in panel.findChildren(QgsCollapsibleGroupBox):
            box.setCollapsed(False)
        dock.im_toggle_btn.setChecked(True)
        for sub in range(dock.st_subtabs.count()):
            dock.st_subtabs.setCurrentIndex(sub)
            for planar in (True, False):
                (dock.st_radio_planar if planar else dock.st_radio_curved).setChecked(True)
                QApplication.processEvents()
                for scroll in dock.tabs.widget(1).findChildren(QScrollArea):
                    if scroll.isVisible():
                        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0, (sub, planar))


if __name__ == "__main__":
    unittest.main()
