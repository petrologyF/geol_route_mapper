# GeolRouteMapper API

`api.describe()` is the source of truth: every operation with its arguments, units, defaults and errors. This page gives the usual order and the traps.

## Order

| Step | Operation | Main arguments | Check |
|---|---|---|---|
| 1 | `check_dem(dem)` | layer name or id | CRS, size, NoData |
| 2 | `set_dem(dem)` | | `get_state()` shows the DEM |
| 3 | `generate_basemap(dem, ...)` | `contour_interval`, `index_interval`, `aux_interval`, `extra_dems`, `fetch_roads`, `road_source`, `streams`, `stream_threshold` (ha), `stream_min_slope` (deg) | a `Basemap` group with one layer per contour class (`Contours_50m`, `_10m`, `_1m`; the finest is hidden), and `Streams` when `streams=True` |
| 4 | `add_outcrop(x, y, ...)`, `update_outcrop(row, ...)`, `delete_outcrop(row)`, `list_outcrops()` | `crs`, `z` (from the DEM when omitted), `strike_deg`, `dip_deg`, `kind`, `label` | the `Outcrops` layer follows at once |
| 4 | `import_outcrops(path=..., crs=..., dem=...)` | or `layer=`; `strike_field`, `dip_field`, `kind_field`, `label_field` | `imported`, `skipped` |
| 5 | `set_stratigraphy(units, contacts)` | units are numbered from the youngest (`order` 0) | `get_stratigraphy()` |
| 6a | `run_planar_model(dem, ...)` | one outcrop: `x0, y0, z0, strike_deg, dip_deg` | `misfit_m` |
| 6b | `run_boundary_model(dem, target_boundary=...)` | `smoothness`, `integration` (`line` or `poisson`) | `misfit_m`, `side_check`, `warnings` |
| 6c | `plan_stratigraphy_model(dem)` then `run_stratigraphy_model(dem)` | every contact at once; `polygons` (default on) adds `Geology_Polygons_*` | `runnable`, `errors` |
| 7 | `plan_print_layout(...)` then `create_print_layout(...)` | `paper`, `landscape`, `scale`, `layers`, `title`, `subtitle`, `legend`, `fine_contours` (default on: the hidden fine layer is printed) | page count |
| 8 | `export_vector(output_dir, layers)`, `export_mbtiles(output_path, ...)` | | files exist |

## Other Operations

| Purpose | Operations |
|---|---|
| Panel and state | `get_state`, `show_dock`, `hide_dock`, `set_tab` |
| DEM gaps | `fill_nodata` |
| Other inputs | `import_geotrail`, `run_curved_model` (older model), `load_trial_json` |
| Trials and saved results | `list_trials`, `select_trial`, `delete_trial`, `reload_trial`, `reload_composition` |
| Symbol colours | `set_symbol_style(mode)`: `black_dot` (default), `unit`, `black` |

Symbol colours and `fine_contours` have no control in the panel; they are API only.

## Outcrop Table

A point file or layer with columns for strike, dip, kind (`boundary` or `attitude`) and label (`A/B` for a contact, `A` for a unit). Strike follows the right-hand rule, in degrees. Elevation is read from the DEM when there is no elevation column.

```python
result = api.import_outcrops(path=r"<folder>/outcrops.csv", crs="EPSG:6676", dem="dem")
print(result["ok"], result.get("imported"), result.get("skipped"))
```

## Traps

- **Rows**: `row` is the table row number from `list_outcrops()`, starting at 1. Deleting a row renumbers the ones below, so list again before the next edit.

- **Declination**: west positive. Pass 0 (or leave the panel at 0) when the clinometer is already corrected. Grid convergence is corrected automatically.
- **Print extent**: without `extent` the whole DEM is used. A large sheet count needs `allow_large=True`; ask the user first.
- **Paths**: give absolute paths. Each call runs inside QGIS, not in your shell's directory.
- **Trials**: each model run adds a `Trial_NN_` group. `list_trials()` before `select_trial` or `reload_trial`.
