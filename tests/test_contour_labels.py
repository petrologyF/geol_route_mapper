# -*- coding: utf-8 -*-
"""Unit tests for contour elevation labels (T-029)."""

import os
import sys
import unittest

_PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PARENT_DIR = os.path.dirname(_PLUGIN_DIR)
if _PARENT_DIR not in sys.path:
    sys.path.insert(0, _PARENT_DIR)

_QGIS_PREFIX = os.environ.get("QGIS_PREFIX_PATH", r"C:\Program Files\QGIS 3.44.15\apps\qgis-ltr")
_PROCESSING_PATH = os.path.join(_QGIS_PREFIX, "python", "plugins")
if os.path.isdir(_PROCESSING_PATH) and _PROCESSING_PATH not in sys.path:
    sys.path.append(_PROCESSING_PATH)

from qgis.core import QgsApplication, QgsProject, QgsVectorLayer  # noqa: E402

from geol_route_mapper.core.basemap_generator import (  # noqa: E402
    LABEL_MAIN,
    LABEL_INDEX,
    LABEL_NONE,
    create_basemap_groups,
    style_contour_layer,
)


def _contour_layer(name="contours"):
    layer = QgsVectorLayer("LineString?crs=EPSG:32654&field=ELEV:double", name, "memory")
    assert layer.isValid()
    return layer


class ContourLabelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # One QgsApplication per process: re-initialising after exitQgis() crashes.
        cls.qgs = QgsApplication.instance()
        if cls.qgs is None:
            cls.qgs = QgsApplication([], False)
            cls.qgs.initQgis()

    def _settings(self, layer):
        labeling = layer.labeling()
        self.assertEqual(labeling.type(), "simple")
        return labeling.settings()

    def test_index_contours_are_labelled_by_default(self):
        layer = _contour_layer()
        style_contour_layer(layer, label_mode=LABEL_INDEX)
        self.assertTrue(layer.labelsEnabled())
        settings = self._settings(layer)
        self.assertEqual(settings.fieldName, 'if("ELEV" = round("ELEV"), to_int("ELEV"), round("ELEV", 2))')
        self.assertTrue(settings.isExpression)
        self.assertGreater(settings.repeatDistance, 0)

    def test_main_contours_are_labelled_in_main_mode_only(self):
        layer = _contour_layer()
        style_contour_layer(layer, "main", label_mode=LABEL_INDEX)
        self.assertFalse(layer.labelsEnabled())
        style_contour_layer(layer, "main", label_mode=LABEL_MAIN)
        self.assertTrue(layer.labelsEnabled())

    def test_label_colour_is_pale_with_a_white_buffer(self):
        layer = _contour_layer()
        style_contour_layer(layer)
        fmt = self._settings(layer).format()
        self.assertEqual(fmt.color().name(), "#555555")
        self.assertTrue(fmt.buffer().enabled())
        self.assertEqual(fmt.buffer().color().name(), "#ffffff")

    def test_none_mode_disables_labels(self):
        layer = _contour_layer()
        style_contour_layer(layer, label_mode=LABEL_INDEX)
        style_contour_layer(layer, label_mode=LABEL_NONE)
        self.assertFalse(layer.labelsEnabled())
        self.assertIsNone(layer.labeling())

    def test_one_basemap_group_replaces_legacy_groups(self):
        project = QgsProject()
        root = project.layerTreeRoot()
        for legacy in ("ベースマップ_等高線のみ", "Basemap_Streams_Roads"):
            root.addGroup(legacy)
        layer = _contour_layer()
        style_contour_layer(layer, label_mode=LABEL_INDEX)
        create_basemap_groups([layer], project=project)
        self.assertEqual([child.name() for child in root.children()], ["Basemap"])
        layers = [n.layer() for n in root.findGroup("Basemap").findLayers()]
        self.assertEqual(len(layers), 1)
        self.assertTrue(layers[0].labelsEnabled())


if __name__ == "__main__":
    unittest.main()
