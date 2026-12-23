# -*- coding: utf-8 -*-
"""層序モデルの一括作図: plan, run, API, button, layer tree and the saved record."""

import json
import os
import sys
import unittest
from unittest.mock import patch

import numpy as np
from osgeo import gdal, osr

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_api_operations as ops  # noqa: E402  (starts QGIS)
from test_api_operations import ApiTestCase, no_dialogs  # noqa: E402
import fold_synth as fs  # noqa: E402

from qgis.core import QgsFeature, QgsFillSymbol, QgsPrintLayout, QgsSingleSymbolRenderer, QgsLayoutItemLabel, QgsLayoutItemMap, QgsRasterLayer, QgsVectorLayer  # noqa: E402
from qgis.PyQt.QtWidgets import QApplication  # noqa: E402

from geol_route_mapper.core import map_legend, composition, surface_cutting, trial_groups  # noqa: E402
from geol_route_mapper.core.structure_modeler import extract_stratum_contours_and_boundary  # noqa: E402
from geol_route_mapper.core.trials import load_trial_json, next_trial_index  # noqa: E402

X, Y, TERRAIN = fs.cut_grid()
EPSG = 6676


def write_synthetic_dem(path):
    """The 2 km box of ``fold_synth`` as a north-up DEM (pixel centres = ``cut_grid``)."""
    n = TERRAIN.shape[0]
    ds = gdal.GetDriverByName("GTiff").Create(path, n, n, 1, gdal.GDT_Float32)
    ds.SetGeoTransform([0.0, fs.SIZE_M / n, 0.0, float(fs.SIZE_M), 0.0, -fs.SIZE_M / n])
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(EPSG)
    ds.SetProjection(srs.ExportToWkt())
    ds.GetRasterBand(1).WriteArray(TERRAIN[::-1].astype(np.float32))
    ds.FlushCache()
    ds = None


def contact_rows(label, units, relation="conformable", priority=0):
    return {"label": label, "relation": relation, "priority": priority, "units": list(units)}


def strat_of(case):
    return case.strat


def vertices(layer):
    return [(v.x(), v.y()) for f in layer.getFeatures() for v in f.geometry().vertices()]


class CompositionCase(ApiTestCase):
    """A dock whose DEM, table and stratigraphy come from one synthetic case."""

    def setUp(self):
        super().setUp()
        self.project.setFileName(os.path.join(self.tmp.name, "project.qgz"))
        path = os.path.join(self.tmp.name, "FoldDEM.tif")
        write_synthetic_dem(path)
        self.dem = QgsRasterLayer(path, "FoldDEM")
        self.project.addMapLayer(self.dem)
        self.dock = self.plugin.dock_widget
        self.dock.st_dem_combo.setLayer(self.dem)
        self.dock.st_coord_mode.setCurrentIndex(1)

    def load(self, case, **kwargs):
        rows = case.make_rows("uniform", 0, **kwargs)
        self.dock._fill_table([r[:7] for r in rows], self.dem.crs())
        self.dock.set_stratigraphy(case.strat)
        return case

    def layer_named(self, text):
        found = self.project.mapLayersByName(text)
        self.assertEqual(len(found), 1, (text, [l.name() for l in self.project.mapLayers().values()]))
        return found[0]

    def names_in(self, group_name):
        group = self.project.layerTreeRoot().findGroup(group_name)
        self.assertIsNotNone(group, group_name)
        return [node.layer().name() for node in group.findLayers()]


class TestUnconformityResult(CompositionCase):
    """One run shared by the tests that only read its result (a run costs about 2.5 s)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._fx = cls("test_run_makes_a_composite_group_and_a_record")
        CompositionCase.setUp(cls._fx)  # not the override below, which copies from this fixture
        cls._fx.case = cls._fx.load(fs.UnconformityCase())
        with no_dialogs():
            cls._fx.result = cls._fx.assert_ok(
                cls._fx.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local", save_json=True)
            )

    @classmethod
    def tearDownClass(cls):
        cls._fx.doCleanups()

    def setUp(self):  # take the shared fixture, do not build another
        self.__dict__.update({k: v for k, v in self._fx.__dict__.items() if not k.startswith("_")})

    def test_run_makes_a_composite_group_and_a_record(self):
        result = self.result
        self.assertEqual(result["group_name"], "Composite_01")
        self.assertEqual(result["executed_by"], "api")
        names = self.names_in("Composite_01")
        for label in ("Y1-Y2", "U", "P-Q", "Q-R"):
            self.assertIn(f"Geologic_Boundary_{label}_Composite_01", names)
        self.assertIn("Attitudes_Composite_01", names)
        by_label = {c["label"]: c for c in result["contacts"]}
        self.assertGreater(by_label["P/Q"]["eroded_share"], 0.1)
        self.assertEqual(by_label["Y1/Y2"]["eroded_share"], 0.0)
        self.assertEqual(result["json_path"], result["composition_path"])
        record = json.load(open(result["composition_path"], encoding="utf-8"))
        self.assertEqual((record["schema_version"], record["kind"], os.path.basename(result["composition_path"])), (1, "composition", "composition_01.json"))
        self.assertEqual(record["stratigraphy"]["contacts"][1]["label"], "U")
        self.assertEqual(record["dem"]["size_px"], [50, 50])
        self.assertEqual(sorted(c["target"] for c in record["cuts"]), ["P/Q", "Q/R", "Y1/Y2"])
        self.assertEqual(record["executed_by"], "api")

    def test_unit_polygons_lie_under_the_lines_and_report_their_area(self):
        names = self.names_in("Composite_01")
        self.assertEqual(names[-1], "Geology_Polygons_Composite_01")
        layer = self.layer_named("Geology_Polygons_Composite_01")
        labels = [u["label"] for u in self.result["units"]]
        self.assertEqual(labels, ["Y1", "Y2", "P", "Q", "R"][: len(labels)])
        total = sum(f.geometry().area() for f in layer.getFeatures())
        self.assertAlmostEqual(total, sum(u["area_m2"] for u in self.result["units"]), delta=total * 0.01)
        styles = set()
        for label in ("U", "P-Q"):  # an unconformity is drawn like any other boundary
            symbol = self.layer_named(f"Geologic_Boundary_{label}_Composite_01").renderer().symbol()
            styles.add((symbol.symbolLayer(0).layerType(), symbol.color().name(), symbol.width()))
        self.assertEqual(styles, {("SimpleLine", "#111111", 0.3)})

    def test_the_print_layout_gets_a_legend_beside_a_narrower_map(self):
        plain = self.assert_ok(self.api.plan_print_layout(scale=10000, dem="FoldDEM", legend=False))
        made = self.assert_ok(self.api.create_print_layout(scale=10000, dem="FoldDEM", title="Test map"))
        layout = self.project.layoutManager().layoutByName(made["layout_name"])
        self.addCleanup(self.project.layoutManager().removeLayout, layout)
        texts = [i.text() for i in layout.items() if isinstance(i, QgsLayoutItemLabel)]
        texts = [text.replace("\n", "") for text in texts]
        for text in ("Test map", "Y1", "地層（上が新しい）", "縮尺 1:10,000", "凡例　Symbols", "層理面の走向及び傾斜"):
            self.assertIn(text, texts)
        maps = [i for i in layout.items() if isinstance(i, QgsLayoutItemMap)]
        self.assertEqual(maps[0].sizeWithUnits().width(), 210.0 - 36.0 - map_legend.PANEL_MM)
        self.assertGreaterEqual(made["pages"], plain["pages"])

    def test_a_record_without_the_polygons_key_draws_them(self):
        record = json.load(open(self.result["composition_path"], encoding="utf-8"))
        del record["polygons"]
        self.assertTrue(composition.options_of(record)["polygons"])

    def test_a_subtitle_alone_and_a_restyled_polygon_layer_still_print(self):
        layer = self.layer_named("Geology_Polygons_Composite_01")
        self.addCleanup(layer.setRenderer, layer.renderer().clone())
        layer.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple({})))
        self.assertEqual(map_legend.legend_entries(self.project)["units"], [])
        made = self.assert_ok(self.api.create_print_layout(scale=10000, dem="FoldDEM", subtitle="Sheet 1", legend=False))
        layout = self.project.layoutManager().layoutByName(made["layout_name"])
        self.addCleanup(self.project.layoutManager().removeLayout, layout)
        self.assertIn("Sheet 1", [i.text() for i in layout.items() if isinstance(i, QgsLayoutItemLabel)])

    def test_a_long_title_gets_room_to_wrap(self):
        short, long = "Map", "デモ C　褶曲・不整合・断層と向斜を含む長い図名"
        self.assertGreater(map_legend.text_block(long, 15, 56.0)[1], map_legend.text_block(short, 15, 56.0)[1])

    def test_wrapped_lines_fit_and_keep_words_and_brackets(self):
        for ja, en in map_legend.SYMBOLS.values():
            for text, size in ((ja, map_legend.TEXT_JA), (en, map_legend.TEXT_EN)):
                lines = map_legend.wrap(text, size, 40.0)
                metrics, mm = map_legend._metrics(size)
                self.assertTrue(all(metrics.horizontalAdvance(line) * mm <= 40.0 for line in lines), lines)
                self.assertEqual("".join(lines).replace(" ", ""), text.replace(" ", ""))
        self.assertIn("certain,", " ".join(map_legend.wrap(map_legend.SYMBOLS["contact"][1], 6.5, 40.0)).split())
        contact = map_legend.SYMBOLS["contact"][0]
        metrics, mm = map_legend._metrics(map_legend.TEXT_JA)  # fonts differ: just too narrow for one line
        ja = map_legend.wrap(contact, map_legend.TEXT_JA, metrics.horizontalAdvance(contact) * mm - 1.0)
        self.assertEqual(ja[-1], "（存在確実，位置正確）")
        for width in range(30, 70):
            lines = map_legend.wrap("デモ　褶曲・不整合・断層", 15, float(width))
            self.assertFalse([line for line in lines if line.startswith("・")], (width, lines))
            metrics, mm = map_legend._metrics(15)
            self.assertFalse([line for line in lines if metrics.horizontalAdvance(line) * mm > width], (width, lines))

    def test_only_the_bedding_symbols_on_the_map_are_listed(self):
        layer = QgsVectorLayer("Point?field=dip:double", "Attitudes_Test", "memory")
        for dip, kinds in ((30.0, ["dipping"]), (0.0, ["dipping", "horizontal"]),
                           (90.0, ["dipping", "horizontal", "vertical"]), (None, ["dipping", "horizontal", "vertical"])):
            feature = QgsFeature(layer.fields())
            feature.setAttributes([dip])
            layer.dataProvider().addFeatures([feature])
            self.assertEqual(map_legend.legend_entries(self.project, [layer])["symbols"], kinds)

    def test_the_print_tab_puts_its_title_on_the_layout(self):
        dock = self.dock
        dock._refresh_export_list()
        dock._tick_export_layers(lambda item: True)
        dock.pr_scale.setCurrentText("1:10000")
        dock.pr_title.setText("Panel title")
        before = {layout.name() for layout in self.project.layoutManager().printLayouts()}
        with no_dialogs():
            dock._on_create_print_layout()
        made = [l for l in self.project.layoutManager().printLayouts() if l.name() not in before]
        self.assertEqual(len(made), 1)
        self.addCleanup(self.project.layoutManager().removeLayout, made[0])
        self.assertIn("Panel title", [i.text() for i in made[0].items() if isinstance(i, QgsLayoutItemLabel)])

    def panel_labels(self, entries, page=(297.0, 210.0)):
        layout = QgsPrintLayout(self.project)
        layout.initializeDefaults()
        map_legend.add_panel(layout, 0, page, 18.0, "T", None, 5000, entries)
        labels = [i for i in layout.items() if isinstance(i, QgsLayoutItemLabel)]
        return layout, sorted(labels, key=lambda i: i.positionWithUnits().y())

    def test_a_long_column_says_what_the_legend_left_out(self):
        entries = {"units": [(f"U{i}", "#cccccc") for i in range(40)], "symbols": list(map_legend.SYMBOLS)}
        layout, labels = self.panel_labels(entries)
        texts = [i.text().replace("\n", "") for i in labels]
        self.assertTrue(any(t.startswith("ほか ") for t in texts))
        for ja, _ in map_legend.SYMBOLS.values():
            self.assertIn(ja, texts)

    def test_the_legend_text_neither_overlaps_nor_leaves_the_page(self):
        entries = {"units": [("美濃帯の付加コンプレックス（混在岩相）" * 2, "#cccccc")] * 1 + [("P", "#dddddd")],
                   "symbols": list(map_legend.SYMBOLS)}
        layout, labels = self.panel_labels(entries, (420.0, 297.0))
        column = [i for i in labels if i.text() not in ("35", "P")]
        for above, below in zip(column, column[1:]):
            self.assertLessEqual(above.positionWithUnits().y() + above.sizeWithUnits().height(),
                                 below.positionWithUnits().y() + 0.01, (above.text(), below.text()))
        for item in labels:
            self.assertLessEqual(item.positionWithUnits().y() + item.sizeWithUnits().height(), 297.0 - 18.0 + 0.01)

    def test_a_long_unit_name_is_written_beside_its_box_only(self):
        name = "美濃帯の付加コンプレックス"
        entries = {"units": [(name, "#cccccc")], "symbols": []}
        layout = QgsPrintLayout(self.project)
        layout.initializeDefaults()
        map_legend.add_panel(layout, 0, (297.0, 210.0), 18.0, "T", None, 5000, entries)
        texts = [i.text().replace("\n", "") for i in layout.items() if isinstance(i, QgsLayoutItemLabel)]
        self.assertEqual(texts.count(name), 1)

    def test_a_reloaded_composition_draws_the_same_polygons(self):
        def areas(group_name):
            layer = self.layer_named(f"Geology_Polygons_{group_name}")
            return sorted((f["unit_label"], round(f.geometry().area())) for f in layer.getFeatures())

        with no_dialogs():
            again = self.assert_ok(self.api.reload_composition(json_path=self.result["composition_path"]))
        self.addCleanup(trial_groups.remove_trial, self.project.layerTreeRoot().findGroup(again["group_name"]))
        self.assertEqual(areas(again["group_name"]), areas("Composite_01"))

    def test_polygons_can_be_left_out(self):
        with no_dialogs():
            result = self.assert_ok(self.api.run_stratigraphy_model(
                dem="FoldDEM", smoothness="local", polygons=False, save_json=False
            ))
        self.addCleanup(trial_groups.remove_trial, self.project.layerTreeRoot().findGroup(result["group_name"]))
        self.assertFalse([n for n in self.names_in(result["group_name"]) if n.startswith("Geology_Polygons")])

    def test_no_line_is_drawn_where_a_surface_is_cut(self):
        case = self.case
        for label, sign in (("P-Q", -1), ("Q-R", -1), ("Y1-Y2", 1)):
            points = vertices(self.layer_named(f"Geologic_Boundary_{label}_Composite_01"))
            self.assertTrue(points, label)
            key = label.replace("-", "/")
            surface = case.surfaces[key]
            gap = [sign * float(surface(x, y) - case.surfaces["U"](x, y)) for x, y in points]
            self.assertGreaterEqual(min(gap), -15.0, label)  # at most about a pixel past the edge

    def test_tab_three_lists_the_group_and_ticks_it_with_the_trials(self):
        tree = self.dock.ex_layer_list
        tops = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
        parent = next(item for item in tops if item.text(0) == "Composite_01")
        self.assertGreaterEqual(parent.childCount(), 5)
        self.dock._check_visible_trials()
        ticked = self.dock._ticked_ids()
        group = self.project.layerTreeRoot().findGroup("Composite_01")
        self.assertTrue({n.layerId() for n in group.findLayers() if n.layer().type() == 0} <= ticked)


class TestUnconformityRun(CompositionCase):
    def setUp(self):
        super().setUp()
        self.case = self.load(fs.UnconformityCase())

    def test_plan_lists_the_cuts_and_runs_nothing(self):
        before = len(self.project.mapLayers())
        with no_dialogs():
            plan = self.assert_ok(self.api.plan_stratigraphy_model(dem="FoldDEM"))
        self.assertTrue(plan["runnable"], plan)
        self.assertEqual(
            sorted((c["target"], c["by"], c["side"]) for c in plan["cuts"]),
            [("P/Q", "U", "below"), ("Q/R", "U", "below"), ("Y1/Y2", "U", "above")],
        )
        self.assertEqual({c["label"]: c["status"] for c in plan["contacts"]}, dict.fromkeys(("Y1/Y2", "U", "P/Q", "Q/R"), "run"))
        self.assertEqual(len(self.project.mapLayers()), before)
        self.assertIsNone(self.project.layerTreeRoot().findGroup("Composite_01"))

    def test_the_record_does_not_disturb_trial_numbers_or_listing(self):
        with no_dialogs():
            result = self.assert_ok(self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local"))
        folder = os.path.dirname(result["composition_path"])
        self.assertEqual(next_trial_index(folder, trial_groups.all_group_names(self.project.layerTreeRoot())), 1)
        self.assertEqual(composition.next_composition_index(folder, ["Trial_07_X"]), 2)
        self.assertEqual(self.api.list_trials()["trials"], [])
        with self.assertRaisesRegex(ValueError, "composition"):
            load_trial_json(result["composition_path"])
        second = self.assert_ok(self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local"))
        self.assertEqual(second["group_name"], "Composite_02")

    def test_the_group_sits_on_top_and_trials_still_switch_alone(self):
        self.project.addMapLayer(QgsVectorLayer("Point?crs=EPSG:6676", "mine", "memory"))
        basemap = trial_groups.add_basemap_group(self.project.layerTreeRoot())
        self.assertEqual(basemap.name(), "Basemap")
        with no_dialogs():
            self.assert_ok(self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local"))
            trial = self.api.run_planar_model(
                dem="FoldDEM", x0=1000.0, y0=1000.0, z0=900.0, strike_deg=0.0, dip_deg=10.0, save_json=False
            )
        root = self.project.layerTreeRoot()
        order = [c.name() for c in root.children()]
        self.assertEqual(order[:2], [trial["group_name"], "Composite_01"])
        self.assertLess(order.index("Composite_01"), order.index("Basemap"))
        composite = root.findGroup("Composite_01")
        self.api.select_trial(trial["group_name"])
        self.assertTrue(composite.isVisible())

class TestFaultRun(CompositionCase):
    def setUp(self):
        super().setUp()
        self.case = self.load(fs.FaultCase())

    def test_the_fault_line_follows_the_fault_and_other_lines_do_not_cross_it(self):
        with no_dialogs():
            result = self.assert_ok(self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local"))
        self.assertIn("Fault_F1_Composite_01", self.names_in("Composite_01"))
        case = self.case
        fault = vertices(self.layer_named("Fault_F1_Composite_01"))
        self.assertTrue(fault)
        slope_px = case.slope * fs.SIZE_M / TERRAIN.shape[0]  # one pixel of horizontal run, in metres of height
        for x, y in fault:
            self.assertLess(abs(float(Fx(case, x, y))), slope_px, (x, y))
        boundary = self.layer_named("Geologic_Boundary_A-B_Composite_01")
        self.assertGreater(boundary.featureCount(), 0)
        for feature in boundary.getFeatures():
            signs = {float(np.sign(Fx(case, v.x(), v.y()))) for v in feature.geometry().vertices()}
            self.assertEqual(len(signs), 1, "one line of A/B reaches both sides of the fault")
        by_label = {c["label"]: c for c in result["contacts"]}
        self.assertEqual(by_label["A/B"]["blocks"], 2)
        self.assertGreater(by_label["A/B"]["band_share"], 0.0)
        self.assertEqual(by_label["F1"]["band_share"], 0.0)

    def test_a_block_without_readings_is_said_in_the_warnings(self):
        rows = self.case.make_rows("uniform", 0, starve_raised=True)
        self.dock._fill_table([r[:7] for r in rows], self.dem.crs())
        with no_dialogs():
            result = self.assert_ok(self.api.run_stratigraphy_model(dem="FoldDEM", smoothness="local"))
        self.assertTrue(any("全体 1 面で代用" in w for w in result["warnings"]), result["warnings"])


def Fx(case, x, y):
    """Terrain minus the fault plane at a point (the sign says which block)."""
    return float(fs.Fold.terrain(x, y)) - float(case.fault_z(x, y))


class TestRefusals(CompositionCase):
    def test_wrong_stratigraphy_is_refused_before_anything_is_drawn(self):
        case = self.load(fs.UnconformityCase())
        broken = json.loads(json.dumps(case.strat))
        broken["contacts"].append(contact_rows("F9", [], "fault", 1))  # the same priority as U
        self.dock.set_stratigraphy(broken)
        with no_dialogs():
            plan = self.assert_ok(self.api.plan_stratigraphy_model(dem="FoldDEM"))
            self.assertFalse(plan["runnable"])
            self.assertTrue(any("重複" in e for e in plan["errors"]), plan["errors"])
            failed = self.assert_failed(self.api.run_stratigraphy_model(dem="FoldDEM"), "invalid_stratigraphy")
        self.assertTrue(failed["errors"])
        self.assertIsNone(self.project.layerTreeRoot().findGroup("Composite_01"))
        self.assertFalse([f for f in os.listdir(self.out) if f.startswith("composition_")])

    def test_a_cutting_contact_without_readings_of_its_own_is_refused(self):
        case = fs.UnconformityCase()
        rows = [r[:7] if not (r[6] == "U") else [*r[:3], None, None, *r[5:7]] for r in case.make_rows("uniform", 0)]
        self.dock._fill_table(rows, self.dem.crs())
        self.dock.set_stratigraphy(case.strat)
        with no_dialogs():
            plan = self.assert_ok(self.api.plan_stratigraphy_model(dem="FoldDEM"))
        self.assertFalse(plan["runnable"])
        self.assertTrue(any("「U」の走向・傾斜の行が 0 件" in e for e in plan["errors"]), plan["errors"])

    def test_a_missing_dem_is_an_error_not_a_dialog(self):
        self.load(fs.UnconformityCase())
        with no_dialogs():
            result = self.api.plan_stratigraphy_model(dem="NoSuchDEM")
        self.assertFalse(result["ok"])


class TestPlanOfOverturnedContacts(unittest.TestCase):
    """Plain planes: ``A`` readings below a contact and ``B`` above mean the contact is upside down."""

    @staticmethod
    def flat(label, units, below, above, z=1000.0, with_readings=False):
        rows = []
        for x, y in ((0, 0), (200, 0), (0, 200), (200, 200)):
            rows.append([x, y, z, 90.0 if with_readings else None, 5.0 if with_readings else None, "boundary", label])
        for x, y in ((50, 50), (150, 150)):
            rows.append([x, y, z - 60, 90.0, 5.0, "attitude", below])
            rows.append([x + 20, y, z + 60, 90.0, 5.0, "attitude", above])
        return rows

    def plan(self, strat, rows):
        return composition.plan_composition(strat, rows, composition.make_fit("standard", "line"))

    def test_an_overturned_conformable_contact_is_left_out_with_a_warning(self):
        strat = {"units": [{"label": "A", "order": 0, "colour": None}, {"label": "B", "order": 1, "colour": None}],
                 "contacts": [contact_rows("A/B", "AB")]}
        plan = self.plan(strat, self.flat("A/B", "AB", below="A", above="B"))
        self.assertEqual(plan["excluded"], ["A/B"])
        self.assertEqual(plan["contacts"][0]["status"], "excluded")
        self.assertTrue(any("逆転" in w for w in plan["warnings"]))
        normal = self.plan(strat, self.flat("A/B", "AB", below="B", above="A"))
        self.assertEqual(normal["excluded"], [])

    def test_an_overturned_unconformity_or_fault_cuts_nothing(self):
        units = [{"label": u, "order": i, "colour": None} for i, u in enumerate("YPQR")]
        for relation, label in (("unconformable", "U"), ("fault", "F")):
            strat = {"units": units, "contacts": [contact_rows(label, "YP", relation, 1), contact_rows("Q/R", "QR")]}
            rows = self.flat(label, "YP", below="Y", above="P", with_readings=True) + self.flat("Q/R", "QR", below="R", above="Q", z=900.0)
            plan = self.plan(strat, rows)
            self.assertEqual(plan["excluded"], [label], plan)
            self.assertEqual(plan["cuts"] + plan["splits"], [])
            self.assertEqual([c["status"] for c in plan["contacts"]], ["excluded", "run"])


class TestButton(CompositionCase):
    def setUp(self):
        super().setUp()
        self.case = self.load(fs.UnconformityCase())

    def click(self, errors=None, confirm=True):
        with patch.object(self.dock, "_show_composition_errors") as show, patch.object(
            self.dock, "_confirm_composition", return_value=confirm
        ) as ask:
            self.dock._on_compose_clicked()
        self.assertIsNone(QApplication.overrideCursor())  # the wait cursor is always given back
        return show, ask

    def test_the_button_is_in_the_stratigraphy_panel(self):
        self.assertEqual(self.dock.st_compose_btn.text(), "一括作図")
        self.assertTrue(self.dock.st_compose_btn.isEnabled())

    def test_errors_stop_it_with_the_reasons_and_nothing_is_drawn(self):
        broken = json.loads(json.dumps(self.case.strat))
        broken["contacts"].append(contact_rows("F9", [], "fault", 1))
        self.dock.set_stratigraphy(broken)
        show, ask = self.click()
        show.assert_called_once()
        self.assertTrue(any("重複" in e for e in show.call_args[0][0]))
        ask.assert_not_called()
        self.assertIsNone(self.project.layerTreeRoot().findGroup("Composite_01"))

    def test_cancelling_the_confirmation_runs_nothing(self):
        show, ask = self.click(confirm=False)
        ask.assert_called_once()
        show.assert_not_called()
        self.assertIsNone(self.project.layerTreeRoot().findGroup("Composite_01"))

    def test_confirming_draws_the_group_and_says_how_much_was_cut(self):
        show, ask = self.click()
        self.assertEqual(ask.call_args[0][0]["cuts"][0]["by"], "U")  # the confirmation got the plan
        self.assertIsNotNone(self.project.layerTreeRoot().findGroup("Composite_01"))
        self.assertIn("Composite_01", self.dock.st_status.text())
        self.assertEqual(self.dock._last_composition["group_name"], "Composite_01")
        self.assertEqual(self.api.get_state()["composition"]["groups"], ["Composite_01"])
        json.dumps(self.api.get_state())

    def test_the_confirmation_text_names_what_will_happen(self):
        from geol_route_mapper.ui.composition_panel import describe_plan

        plan = self.dock.plan_composition_for(self.dem, smoothness="local")
        text = describe_plan(plan)
        for part in ("作図する境界", "「P/Q」を不整合・断層「U」の下側", "「Y1/Y2」を不整合・断層「U」の上側"):
            self.assertIn(part, text)


class TestContourStopsAtTheBand(unittest.TestCase):
    """Real ``gdal:contour`` on a masked raster: lines end at the band, whatever its slant."""

    @classmethod
    def setUpClass(cls):
        ops.base.TestGeolRouteMapperAPI.setUpClass.__func__(cls)

    def write(self, path, array, nodata):
        n = array.shape[0]
        ds = gdal.GetDriverByName("GTiff").Create(path, n, n, 1, gdal.GDT_Float32)
        ds.SetGeoTransform([0.0, 10.0, 0.0, 10.0 * n, 0.0, -10.0])
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(EPSG)
        ds.SetProjection(srs.ExportToWkt())
        band = ds.GetRasterBand(1)
        band.SetNoDataValue(nodata)
        band.WriteArray(array.astype(np.float32))
        ds.FlushCache()

    def lines(self, tmp, angle, thin):
        n = 60
        gy, gx = np.mgrid[0:n, 0:n]
        x, y = gx * 10.0 + 5.0, (n - gy) * 10.0 - 5.0
        terrain = np.full((n, n), 1000.0)
        stratum = 1000.0 + 0.4 * (x - 300.0) + 0.1 * (y - 300.0)  # its line ΔZ = 0 crosses the whole raster
        fault = (x - 300.0) * np.cos(angle) + (y - 300.0) * np.sin(angle)
        band = surface_cutting.fault_band(fault)
        if thin:
            band &= fault >= 0  # only the pixels on one side
        masked = np.where(band, -9999.0, stratum)
        self.write(os.path.join(tmp, "dem.tif"), terrain, -9999.0)
        self.write(os.path.join(tmp, "stratum.tif"), masked, -9999.0)
        raw = extract_stratum_contours_and_boundary(
            os.path.join(tmp, "dem.tif"), os.path.join(tmp, "stratum.tif"), output_dir=tmp,
            contour_interval=20.0, model_name="band", load_layers=False,
        )
        boundary = QgsVectorLayer(raw["boundary_path"], "b", "ogr")
        contours = QgsVectorLayer(raw["stratum_contours_path"], "c", "ogr")
        return fault, boundary, contours, (x, y)

    def test_no_line_crosses_the_band_for_any_slant_and_for_a_one_sided_band(self):
        import tempfile

        for degrees in (0, 20, 45, 70, 90):
            for thin in (False, True):
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                    fault, boundary, contours, _ = self.lines(tmp, np.radians(degrees), thin)
                    plane = lambda px, py: (px - 300.0) * np.cos(np.radians(degrees)) + (py - 300.0) * np.sin(np.radians(degrees))
                    for layer in (boundary, contours):
                        self.assertGreater(layer.featureCount(), 0, (degrees, thin))
                        for feature in layer.getFeatures():
                            # a line may stop half a pixel short of a no-data pixel, which can lie just across the plane
                            signs = {float(np.sign(plane(v.x(), v.y()))) for v in feature.geometry().vertices() if abs(plane(v.x(), v.y())) > 7.1}
                            near = sorted((round(plane(v.x(), v.y()), 1), round(v.x()), round(v.y())) for v in feature.geometry().vertices())
                            self.assertLessEqual(len(signs), 1, (degrees, thin, layer.name(), near[:3], near[-3:]))


if __name__ == "__main__":
    unittest.main()
