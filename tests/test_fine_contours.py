"""Auxiliary contours: a hidden layer of their own, added by the print layout."""
import unittest

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsLayoutItemMap,
    QgsProject,
    QgsVectorLayer,
)

from geol_route_mapper.core import basemap_generator as bg
from geol_route_mapper.core import print_layout


def _layer(role, name):
    layer = QgsVectorLayer("LineString?crs=EPSG:6676&field=ELEV:double", name, "memory")
    bg.style_contour_layer(layer, role)
    return layer


class TestFineContours(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qgs = QgsApplication.instance()
        if cls.qgs is None:
            cls.qgs = QgsApplication([], True)
            cls.qgs.initQgis()

    def setUp(self):
        self.project = QgsProject.instance()
        self.project.clear()
        self.main = _layer("main", "Contours_10m")
        self.aux = _layer("aux", "Contours_1m")
        self.other = QgsVectorLayer("LineString?crs=EPSG:6676", "notes", "memory")
        self.project.addMapLayer(self.other)
        bg.create_basemap_groups([self.main, self.aux])
        self.root = self.project.layerTreeRoot()

    def tearDown(self):
        self.project.clear()

    def _drawn(self, **kwargs):
        layout = print_layout.create_print_layout(
            self.project, (0, 0, 500, 500), QgsCoordinateReferenceSystem("EPSG:6676"), **kwargs
        )
        item = next(i for i in layout.items() if isinstance(i, QgsLayoutItemMap))
        return item, [layer.name() for layer in item.layers()]

    def _shown(self):
        return self.root.findLayer(self.aux.id()).itemVisibilityChecked()

    def test_off_on_screen_on_in_print(self):
        self.assertFalse(self._shown())
        for layers in ([self.main], None):
            item, names = self._drawn(layers=layers)
            self.assertIn("Contours_1m", names)
            self.assertLess(names.index("Contours_10m"), names.index("Contours_1m"))  # fine lines below
            self.assertTrue(item.keepLayerSet())
        self.assertFalse(self._shown())

    def test_left_out_on_request_even_when_shown_on_screen(self):
        self.root.findLayer(self.aux.id()).setItemVisibilityChecked(True)
        for layers in ([self.main, self.aux], None):
            self.assertNotIn("Contours_1m", self._drawn(layers=layers, fine_contours=False)[1])
        self.assertTrue(self._shown())

    def test_not_added_without_the_other_contours(self):
        self.assertEqual(self._drawn(layers=[self.other])[1], ["notes"])

    def test_a_project_without_the_layer_still_follows_the_canvas(self):
        self.project.removeMapLayer(self.aux.id())
        self.assertFalse(self._drawn()[0].keepLayerSet())

    def test_choice_on_screen_survives_a_new_basemap(self):
        self.root.findLayer(self.aux.id()).setItemVisibilityChecked(True)
        fresh = _layer("aux", "Contours_1m")
        bg.create_basemap_groups([_layer("main", "Contours_10m"), fresh])
        self.assertTrue(self.root.findLayer(fresh.id()).itemVisibilityChecked())


if __name__ == "__main__":
    unittest.main()
