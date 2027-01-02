# GeolRouteMapper

**GeolRouteMapper** is a QGIS 3.28+ plugin for geological field survey preparation. It builds a survey basemap from a DEM, models a stratum surface from strike and dip, draws the geological boundary ($\Delta Z = 0$), and exports the result for mobile mapping apps.

[日本語版 README (README.ja.md)](README.ja.md)

The plugin has three tabs: `1. ベースマップ`, `2. 地層モデル`, `3. 出力`. The input DEM is chosen in `1. ベースマップ`; the other tabs use the same DEM and show its name ("使っている DEM:").

**Survey areas** (`調査範囲`, the first row of the panel): "登録" draws a rectangle or a polygon on the map and saves it under a name, either in the project or shared by all projects on this PC. Choosing an area sets the basemap range and the output range to it; "指定なし" leaves the ranges as they are. "調査範囲" at the top of each range list puts the chosen area into that range only (a polygon area still gives its polygon). The chosen area is outlined in the `Target range` guide layer (never printed or exported) and the map zooms to it. "削除" removes the chosen area. "出力" saves the chosen area as a polygon in a GeoPackage (a `name` column; the file name is asked, and when `.gpkg` has to be added to it, a file of that name that exists is replaced only after asking) and adds it to the map unticked, so that it can be shared without getting into the print or the export (tick it to show, print or export it). "取込" registers polygons from a file (GeoPackage, Shapefile, GeoJSON, KML; a GeoPackage with several layers asks which one) or from a polygon layer on the map: each polygon becomes one area, named by its `name` column (any value, `0` included) or else, when the column is missing, NULL or blank, `<layer name>_<number>`. An outline that is not valid (crossing itself, for instance) is repaired; one that leaves no polygon is skipped, and the panel says once how many were repaired and skipped. A name already in the list asks each time (rename to `_2`, overwrite, or skip). A layer whose CRS has no EPSG code is refused; reproject it first. A new name may have up to 64 characters, may not end with "（共有）" and may not be `Contours_Only` or `Streams_Roads` (group names of an earlier version); such a polygon is skipped on import, with the reason. While an area is chosen and the basemap range is that area, "ベースマップを生成" makes the group `Basemap_<area name>` (for a shared area `Basemap_<area name>（共有）`, as the list shows it, so that a project area of the same name keeps its own group and file): each area keeps its own basemap, and making it again for the same area replaces that group in place. With "指定なし", or when the basemap range was drawn elsewhere (another rectangle, the map view or the whole DEM), the single `Basemap` group is replaced as before, and the basemaps of the areas are left as they are. The API `generate_basemap(extent=...)` follows the same rule; its extent is a rectangle, so a polygon area gives `Basemap` there. The chosen area is kept with the project. Registering a name that the same store already holds asks before replacing it (a project area and a shared one may share a name; the shared one is listed as "name（共有）"). A stored value or entry that cannot be read is moved aside, never deleted, to `areas_broken_<date>_<time>` next to the areas, and the panel says so once.

## Network access and privacy

- **Roads** (on by default): the plugin downloads them from GSI (`cyberjapandata.gsi.go.jp`, Japan only) or the Overpass API (`overpass-api.de`, `overpass.kumi.systems`). These services learn the area you are mapping (tile numbers or the latitude/longitude box) and your IP address. Untick "道路を取得する" to send nothing. Credit the road source when you share a map.
- Nothing else is sent, and nothing is sent to the developer.

## Before using a model in the field

- **Magnetic declination**: one field, west positive. Enter it when strikes were read against magnetic north. Enter 0 when the clinometer is already corrected. The grid convergence of the DEM CRS is always corrected automatically.
- **Misfit**: `misfit_m` in each trial's `Outcrops_*` layer is outcrop elevation minus modeled surface elevation.
- **Input**: outcrop input is stored in the QGIS project. Save the project before closing.
- **Outputs**: written to `<project>_geol/` beside the project (a plugin folder for an unsaved project). Earlier files are never overwritten.
- **Scratch layers**: with 「一時スクラッチレイヤで作る」 (below the survey area row, above the tabs) on, the panel makes the basemap, trial and composition layers as memory layers written to no file, and writes no trial or composition JSON; they are gone when QGIS closes. Filled or joined DEMs go to a temporary folder, removed when the project is closed, a new one is started or another is opened. A project saved while it refers to such a temporary DEM loses that reference when it is opened again.

## Features

1. **Basemap (`core/basemap_generator.py`, `core/dem.py`)**
   - Optional **NoData fill** (`gdal.FillNodata`, off by default, maximum search distance 1–100 pixels). It runs first, before the UTM reprojection, and adds the result as `<name>_filled`. It suits small inland gaps. It also fills coasts and data edges as far as the search distance, so a sea can take land elevations.
   - Reprojects a geographic-CRS DEM to the UTM zone of the area (`ensure_projected_dem()`).
   - **Contours in three classes**: index (default 50 m), main (10 m), and optional auxiliary (1 m) lines. One GDAL contour run (`gdal.ContourGenerateEx`, not through Processing) at the smallest interval, then the lines go into **one layer per class** (e.g. `Contours_50m`, `Contours_10m`, `Contours_1m`), each switched and restyled on its own. The auxiliary layer is hidden on screen (tick it in the layer panel to see it) and is added to print layouts unless `fine_contours=False` (API only; the panel has no switch). Line vertices are thinned by up to half a cell (at most 1 m) so the map redraws fast; tick **Draw contours in high detail** (等高線を高精度で描画, API `detailed_contours=True`) to keep every vertex, for finer lines that draw more slowly. Elevation labels: index only / main and index / none. Roads follow. Roads come from GSI vector tiles or OpenStreetMap (your choice of order). If both fail, you can pick a local road file (GeoJSON, GML, GeoPackage, Shapefile, FlatGeobuf). If you cancel the picker, the basemap is made without roads.
   - **Streams** (off by default; tick "沢を抽出する"): drawn from the DEM with NumPy only (no GRASS, no Processing; `core/streams.py`). D8 flow directions, pits routed out to their lowest spill point, flow accumulation; a cell is a stream when its catchment is at least "集水面積閾値 (沢)" (default 5 ha, an area so the result does not depend on the cell size) and the terrain is at least "平地除外の傾斜閾値 (沢)" steep (default 2°; flat gaps and pieces shorter than 20 m along a stream are evened out). Lines are split at confluences and thinned by one cell. On a 1 m DEM of about 2600 x 2400 cells it took about 9 s. The lines look different from the earlier GRASS version. Only the DEM inside the range is used, so streams stop at its edge: water from outside the range is not counted. Over 20,000,000 cells (about 2-3 GB of memory, more on a DEM with many pits) the panel asks first (the default, "やめる", leaves out only the streams and makes the rest), and the Python API stops unless `allow_large_streams=True`.
   - The target range is chosen from one drop-down list (like the DEM list), from the top: "調査範囲" (the survey area chosen above the tabs), "地図で指定" (drag a rectangle), "今の表示範囲" (the map view), "全体" (the whole DEM). Choosing the shown item again repeats it (for example, drag again). The list shows the item that set the current range; at the start it shows "調査範囲" (the range is the whole DEM until an area is chosen above the tabs). How each range was set is saved with the project, together with the range, as a fixed key of the item (not its text or place in the list), so renaming or adding items later does not shift it; projects that saved the item text still open. A status line shows the whole DEM or the size in km, and a dotted frame is drawn on the map. The DEM is cut to the range before the contours are made, which is what keeps large DEMs fast.
   - Adds one `Basemap` group below the trial and import groups and **above your own layers** such as a background map (roads, streams, contours from top). A new run replaces the old group and its layers. The style is pale grey, for a black-and-white print that you write on by hand. Contours: index `#666666` 0.30 mm, main `#999999` 0.18 mm, auxiliary `#ADADAD` 0.08 mm; labels `#555555` with a white buffer. Roads: `#555555` at 90%, by class after the GSI Maps (地理院地図) road style: car roads by width rank (GSI `rnkWidth`) 0.40 / 0.53 / 0.79 / 1.06 / 1.32 mm (the widest is thinner than GSI's, so the contours under it stay visible), trails and stone steps 0.26 mm dashed (dash 6, gap 2 line widths), roads in tunnels 0.13 mm dashed. OSM roads get the same classes from `highway` (e.g. `path`, `footway`, `steps` are trails). GSI road edges and medians (codes 22xx, also in the zoom-16 tiles) double the centre lines, so they are kept as a rule that is switched off. Each class is one rule of a rule-based renderer, so you can restyle it by hand. A road of unknown class, and a local file without `ft_code` or `highway`, is one thin line, 0.35 mm. Streams: light blue `#3FA9E0` 0.25 mm. There is no hillshade. The 等高線の色 button (under the auxiliary interval) picks one colour for every contour; the classes keep it and differ by width and opacity (main 67 %, auxiliary 54 %). Without a choice the greys above stay.

2. **Structure modeling (`core/structure_modeler.py`, `core/models/`)**
   - **Planar model** (`planar`): one outcrop $(x_0, y_0, z_0)$ with strike (`0–360°`, Right-Hand Rule) and dip (`0–90°`, vertical beds are refused).
   - **Boundary + surrounding attitudes** (`boundary`): draw one contact (for example `A/B`) through a few boundary outcrops, following the averaged bedding around it. Rows carry a kind (`boundary` or `attitude`) and a label (`A/B` or `A`); the kind is inferred from the label (a `/` means boundary). A boundary row needs no strike and dip. The readings are turned into upward unit normals and averaged with Gaussian distance weights and a pull to the regional mean normal (angles are never averaged; a `smoothness` preset — local / standard / smooth / almost planar — sets how closely nearby readings are followed), the mean gives a local gradient, and the surface is the boundary elevation plus the line integral of that gradient from each boundary point (several boundary points are blended by $1/d^2$, so the surface passes through all of them). The panel shows the target boundary and which labels to follow; by default the two units beside the target. After a run it checks that the readings of the two units lie on opposite sides of the surface and names any reversed reading. In the layer tree, trials (`Trial_NN_…`, newest on top; older ones fold) sit above imported groups, then `Basemap`, then your own layers; inside a trial the order is `Attitudes_…`, `Outcrops_…`, `Geologic_Boundary_…`, `Stratum_Contours_…`. The followed readings are drawn on an `Attitudes_…` layer as strike/dip marks with the dip in degrees beside each inclined one. By default the bar, tick and number are black and only the centre dot takes the unit's colour, so the marks read on coloured geology; a boundary reading is black and a flagged one orange. There is no control in the panel; `set_symbol_style(mode)` in the API switches all marks between `black_dot` (default), `unit` (whole mark in the unit's colour) and `black`. A boundary row that carries a strike and dip is followed with a prior weight of 2.0 (`boundary_weight` in the API; ordinary readings weigh 1), and a row without them still anchors the surface. Readings far from their surroundings (leave-one-out angle, Huber weights) are flagged and down-weighted, never deleted; with 3 or fewer readings they are only reported. Limit: the averaged gradient field is not conservative, so the result depends on the straight integration path (exact for uniform readings, approximate for strongly bent ones). The panel's "面の作り方" choice (API: `integration: "poisson"`) instead solves one global least-squares problem on a 40-node grid so that the surface follows the same gradient field everywhere (no path dependence; boundary points are held by a strong soft constraint). It gives a smoother surface for a nearly planar bed with noisy readings; on synthetic gentle folds (25 evenly spread readings, no noise) its error was about 1.5 to 2.3 times that of the line integral, so `line` stays the default. Reversing the dip direction of one reading is not detected automatically for gently dipping beds (about 15° or less), because the normal changes little.
   - The older dip-constrained model (`curved`) stays registered so that saved trials still reload; it is no longer offered in the panel.
   - Outcrops can be typed (latitude/longitude or DEM coordinates), picked on the map, imported from selected points of a point layer or CSV layer, or read from a GeoTrail package (ZIP). A missing elevation is read from the DEM. Strike and dip also accept Japanese notation such as `N30E 50W`.
   - Extracts stratum contours and the geological boundary ($\Delta Z = Z_{\text{terrain}} - Z_{\text{stratum}} = 0$).
   - **層・境界 panel** (collapsed until the table has labels): lists the units from the youngest down (move them with the up/down buttons) and the contacts, each with its relation (conformable / unconformable / fault / none), a cutting order for unconformities and faults (larger is cut last), the number of outcrops (place only / with attitude) and whether a trial was run for it. A contact is not limited to neighbours (`D/A` is fine) and may be a fault ID such as `F1`. "None" means not confirmed or not touching: no line is drawn. The outcrop table stays the only list of outcrops (kind and label are the key); a filter above it hides the rows of other units or contacts without moving any row, so row numbers in messages stay the same. The panel is kept in the project (variable `grm_stratigraphy`) and in every trial file. This cycle still draws one chosen contact per run; the relations are kept for later models. When a reloaded trial has another stratigraphy, you choose to replace it, keep the current one, or cancel (API: `reload_trial(stratigraphy_policy="keep"|"replace")`, default `keep`; `get_stratigraphy()` and `set_stratigraphy(units, contacts)`).
   - Registers each run as a flat `Trial_NN_<model_name>` group (`Planar`, or the target boundary in ASCII letters and digits, e.g. `A/B` becomes `A_B`; there is no name field, the boundary model is the default, and a trial is renamed in the comparison list). Only the selected trial is visible; several can be overlaid for comparison. Every run is saved to `trial_NN.json` (schema v4; in `<project>_geol/trials/`, or `geol_trials/` for an unsaved project) and can be redrawn from it. Older v1 to v3 files are read (their stratigraphy is inferred from the labels); files that use a removed model are refused with a message.
   - **層序モデルを一括作図** (button at the bottom of the 層・境界 panel; API `plan_stratigraphy_model()` / `run_stratigraphy_model()`): draws every contact of the stratigraphy at once into one `Composite_NN` group, cut by the unconformities and faults. A contact is fitted alone with the boundary model; an unconformity or fault is fitted from the rows labelled with its own name only (so it needs its own strike/dip rows). A later unconformity keeps only the side of each contact that lies on its own side of it (decided by the unit order); a later fault divides every older contact into two blocks that are fitted separately and leaves a no-data band along the fault, so no line crosses it (`Fault_<ID>` layer). No throw is restored. Contacts whose units lie the wrong way round, `none` contacts and contacts without boundary points are left out with a message; wrong input (duplicate cutting order, an unconformity that does not separate two units, a contact across an unconformity) is refused before anything is drawn. The result is `Composite_NN` (boundary lines, stratum contours, fault lines, readings) and `composition_NN.json` beside the trial files (it is not a trial; trial JSON stays schema v4). Surfaces are solved on a lattice of at most 160 x 160 nodes and interpolated, so a very large DEM stays fast (a 2000 x 2000 px DEM took about 7 s in a test). While it runs, a progress dialog with a cancel button is shown; cancelling adds nothing to the project. If two cutting contacts (unconformity or fault) share a cutting order, the panel says so at once. The button next to it, "保存した作図を再描画…" (API `reload_composition()`), draws a saved `composition_NN.json` again as a new `Composite_NN` group with the stratigraphy, outcrops and options stored in it (the outcrop table and the panel are left as they are; no new JSON is written).
   - **Unit polygons**: drawing the whole stratigraphy also adds `Geology_Polygons_*`, the units at the surface, and gives the contacts geological map line styles (`polygons=False` in the API leaves them out).

3. **Export (`core/exporter.py`)**
   - **Vector export**: you tick the layers to export. Nothing is exported by default. Output is `EPSG:4326` UTF-8 **GeoJSON** or **FlatGeobuf** with `stroke_color`, `stroke_width`, `stroke_opacity` (line opacity, 0-1) and `stratum_name` attributes.
   - **Offline MBTiles**: packages the ticked layers (not the visible ones) into one `.mbtiles` file (default Z12–Z20) for a chosen range. Visibility is changed only while it runs and then restored.

## Usage

The same steps are shown in the panel through the **"?"** button at the top right of tab 1.

1. **Get a DEM**: GSI "Fundamental Geospatial Data – DEM" (Japan, 5 m / 10 m; convert JPGIS (GML) to GeoTIFF), or JAXA ALOS AW3D30 / Copernicus DEM (GeoTIFF). To join several tiles, use *Raster → Miscellaneous → Build Virtual Raster* and select the resulting `.vrt`.
2. **Add it to QGIS** (**Layer → Add Layer → Add Raster Layer**) and check the CRS and value range.
3. **Tab 1**: pick the DEM ("入力DEM:", directly above "つなげる DEM"; the other tabs show its name and use the same DEM), set the options, and press "ベースマップを生成".
4. **Tab 2**: click **"地図で露頭を追加"** to enter outcrops (kind, unit, strike/dip) directly on the map, The outcrops in the table appear on the map as T marks before any run (the centre dot tells the unit, a boundary is black, and inclined beds carry their dip in degrees; the strike appears on hover), or press **"データから読込 ▸"** (next to it; the panel is closed until then) to import a point layer, CSV/GPKG/GeoJSON/SHP file, or GeoTrail ZIP; the input sub-tab has three steps (**1. 露頭データ**, **2. 層・境界と露頭表**, **3. モデル**; none is disabled by another); declination, coordinate display and the layer contour interval are in the closed **"詳細設定"** box, whose title shows the current values (e.g. `詳細設定（偏角 W7.5°・間隔 10 m）`); press **"地層等高線・境界線を作図"**.
5. **Tab 3**: (1) tick the layers to output (vector and raster, in a tree by group; ticking a group row ticks all its layers; quick buttons for Basemap, visible trials, all visible, none); (2) choose a format, which shows only its own settings: vector (GeoJSON or FlatGeobuf; rasters are skipped), MBTiles, or print layout; (3) press the one main button. MBTiles and print share one range selector; its list ends with "ベースマップと同じ" (the range of the last basemap made). To print: choose paper (A4 / B4 / A3), orientation and scale (1:2,500 / 5,000 / 10,000). The panel shows the page count, and "印刷レイアウトを作成" makes one QGIS layout with a page per tile (5 % overlap, longitude/latitude ticks outside the frame, scale bar, a north mark with the magnetic declination from Tab 2, page number, and the number of the next page outside each side that has one, such as `→ 2`); the layout is named like `Print_A4_P_5000`. Pages run from the top left of the range, and the ticked layers are fixed into the layout. More than 20 pages asks for confirmation. A print layout with unit polygons puts a title and geological legend panel to the right of the map (units youngest first, plus the symbols drawn); the title is typed in the panel, `subtitle` and `legend` are API only.

A field workflow with diagrams is in the [Japanese README](README.ja.md#地質調査のワークフロー).

## Use with an AI agent (optional)

The plugin works on its own. An AI agent such as Claude Code can also operate it in your open QGIS through [QGIS_code](https://github.com/petrologyF/qgis_code), a plugin that runs PyQGIS sent from a terminal. Three steps:

1. **Plugins**: install QGIS_code ([Releases](https://github.com/petrologyF/qgis_code/releases)) and GeolRouteMapper, then turn on **Plugins → QGIS_code → Allow external control**.
2. **Client**: `pipx install git+https://github.com/petrologyF/qgis_code`, then check with `qgis-remote --list`.
3. **Skill**: copy `skills/geol-route-mapper/` from this repository into your agent's skills folder (for Claude Code, `~/.claude/skills/geol-route-mapper/`).

Then ask in plain words, for example "make a survey basemap from this DEM with GeolRouteMapper". While external control is on, any program running as your user can run Python in QGIS; turn it off when unused.

## Requirements

- **QGIS**: 3.28 LTR or later (tested on QGIS 3.44.15 LTR with PyQt5, GDAL, NumPy).
- No other Python packages are needed.

## Installation

### Quick install and test (Windows)

```powershell
.\reinstall.ps1
# Optional: specify a QGIS profile or skip tests
.\reinstall.ps1 -Profile my_profile
.\reinstall.ps1 -SkipTests
```

This runs the unit tests, deploys the plugin to `%APPDATA%\QGIS\QGIS3\profiles\<Profile>\python\plugins\geol_route_mapper`, and packages `dist/geol_route_mapper.zip`. Tests, notes, and agent files are left out of the ZIP.

### Install from ZIP (all platforms)

1. In QGIS, open **Plugins → Manage and Install Plugins… → Install from ZIP**.
2. Select `dist/geol_route_mapper.zip`.
3. Enable **GeolRouteMapper** and open it from the Plugins menu or toolbar.

## Testing

```powershell
& "C:\Program Files\QGIS 3.44.15\bin\python-qgis-ltr.bat" -m unittest discover -s tests -v
```

## Project structure

- `__init__.py`, `plugin_main.py`: QGIS plugin entry point and dock lifecycle.
- `core/dem.py`: NoData fill, DEM check, exact value range for contours.
- `core/basemap_generator.py`: contours, `generate_basemap()`. `core/streams.py`: stream lines with NumPy (no Qt). `core/roads.py`: GSI / OSM / local roads and source credits.
- `core/print_layout.py`: page grid arithmetic and the print layout.
- `core/structure_modeler.py`: RHR normal conversion, planar and dip-constrained rasters, $\Delta Z = 0$ extraction.
- `core/models/`: model registry (`planar`, `boundary`, and the legacy `curved`) and the `StructureModel` contract.
- `core/stratigraphy.py`: units, their order and the relation of each contact (no outcrops are stored there). `core/trials.py`: trial numbering and JSON (v4) load/save. `core/trial_groups.py`: layer-tree groups.
- `core/azimuth.py`: declination and grid convergence. `core/attitude.py`: strike/dip notation.
- `core/outcrop_import.py`, `core/geotrail_import.py`: point and GeoTrail import.
- `core/exporter.py`: GeoJSON / FlatGeobuf / MBTiles.
- `core/api.py`: scripting API. `core/utils.py`: logging, notices, Processing resolver, UTM reprojection.
- `ui/main_dock.py`: dock shell. `ui/tab_basemap.py`, `ui/tab_model.py`, `ui/tab_export.py`: the three tabs. `ui/common.py`: shared constants.
- `tests/`: unit tests. `reinstall.bat`, `reinstall.ps1`: test, deploy, and ZIP scripts.

## License

MIT License. See [LICENSE](LICENSE).
