# -*- coding: utf-8 -*-
"""Geological structure modeling: planar (monoclinal) and curved (folded) strata.

Strike and Dip Convention (Right-Hand Rule, RHR):
    - Strike (0-360 deg): Clockwise azimuth from North (+Y) along the horizontal
      line on the bedding plane such that the plane dips downward to the right
      (dip direction = strike + 90 deg clockwise).
    - Dip (0-90 deg): Angle of steepest descent below the horizontal plane.
"""

import math
import os
import shutil
import tempfile

import numpy as np
import processing
from osgeo import gdal
from qgis.core import (
    QgsProject,
    QgsRectangle,
    QgsReferencedRectangle,
    QgsVectorLayer,
)

from . import trial_groups
from .interpolation import check_no_duplicates, outcrops_xy
from .dem import with_exact_range
from .persistence import safe_stem
from .trial_style import style_boundary, style_stratum_contours, trial_colours
from .utils import log_error, log_info


def strike_dip_to_normal(strike_deg, dip_deg):
    """Convert RHR strike and dip (degrees) to an upward unit normal vector (nx, ny, nz).

    Right-Hand Rule (RHR):
        Looking along the strike azimuth ``strike_deg`` (clockwise from North),
        the stratum dips downward to the right (``dip_dir = strike_deg + 90``).

    Args:
        strike_deg (float): Strike azimuth in degrees [0, 360].
        dip_deg (float): Dip angle in degrees [0, 90).

    Returns:
        tuple[float, float, float]: Unit normal vector (nx, ny, nz) with nz > 0.

    Raises:
        ValueError: If strike or dip is out of valid range (including vertical dip >= 90).
    """
    if not (0.0 <= strike_deg <= 360.0):
        raise ValueError(f"走向は 0〜360° で入力してください（入力値: {strike_deg}）。")
    if not (0.0 <= dip_deg < 90.0):
        raise ValueError(
            f"傾斜は 0° 以上 90° 未満で入力してください（入力値: {dip_deg}）。"
            "垂直な地層（傾斜 90° 以上）は、標高面として表せないため扱えません。"
        )

    dip_dir_rad = math.radians(strike_deg + 90.0)
    dip_rad = math.radians(dip_deg)

    nx = math.sin(dip_dir_rad) * math.sin(dip_rad)
    ny = math.cos(dip_dir_rad) * math.sin(dip_rad)
    nz = math.cos(dip_rad)
    return (nx, ny, nz)


def _read_dem_grid(dem_path):
    """Read DEM metadata and pixel-center coordinate grids (X, Y)."""
    ds = gdal.Open(dem_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Unable to open DEM raster: {dem_path}")

    band = ds.GetRasterBand(1)
    terrain = band.ReadAsArray().astype(np.float64)
    nodata = band.GetNoDataValue()
    gt = ds.GetGeoTransform()
    proj = ds.GetProjection()
    rows, cols = terrain.shape

    col_idx = np.arange(cols, dtype=np.float64) + 0.5
    row_idx = np.arange(rows, dtype=np.float64) + 0.5
    cc, rr = np.meshgrid(col_idx, row_idx)

    x_grid = gt[0] + cc * gt[1] + rr * gt[2]
    y_grid = gt[3] + cc * gt[4] + rr * gt[5]

    ds = None
    return terrain, nodata, gt, proj, x_grid, y_grid


def _write_float_geotiff(output_path, array, gt, proj, nodata=-9999.0):
    """Write a 2D NumPy array as a Float32 GeoTIFF matching reference GeoTransform/CRS."""
    driver = gdal.GetDriverByName("GTiff")
    rows, cols = array.shape
    out_ds = driver.Create(output_path, cols, rows, 1, gdal.GDT_Float32)
    if out_ds is None:
        raise RuntimeError(f"Failed to create output GeoTIFF: {output_path}")
    out_ds.SetGeoTransform(gt)
    if proj:
        out_ds.SetProjection(proj)
    out_band = out_ds.GetRasterBand(1)
    out_band.SetNoDataValue(float(nodata))
    out_band.WriteArray(array.astype(np.float32))
    out_band.FlushCache()
    out_ds = None
    return output_path




def create_planar_stratum_raster(dem_path, output_path, x0, y0, z0, strike_deg, dip_deg):
    """Generate a planar stratum elevation raster Z_stratum matching the input DEM grid.

    Uses the plane equation:
        z(x, y) = z0 - (nx * (x - x0) + ny * (y - y0)) / nz
    """
    nx, ny, nz = strike_dip_to_normal(strike_deg, dip_deg)
    terrain, nodata, gt, proj, x_grid, y_grid = _read_dem_grid(dem_path)

    z_stratum = z0 - (nx * (x_grid - x0) + ny * (y_grid - y0)) / nz
    _mask_and_write_stratum(output_path, terrain, nodata, gt, proj, z_stratum)
    log_info(
        f"Created planar stratum raster (strike={strike_deg}, dip={dip_deg}) at {output_path}"
    )
    return output_path


def create_dip_constrained_stratum_raster(
    dem_path, output_path, outcrop_attitudes, power=2.0
):
    """Curved stratum raster: the bedding plane of each outcrop, blended by 1/distance**power.

    ``outcrop_attitudes`` are ``(x, y, z, strike_deg, dip_deg)`` tuples; every outcrop
    needs a strike and dip. The surface passes through each outcrop's plane there.
    """
    if not outcrop_attitudes:
        raise ValueError("走向・傾斜のある露頭が 1 点以上必要です。")
    if any(len(o) < 5 or o[3] is None or o[4] is None for o in outcrop_attitudes):
        raise ValueError("すべての露頭に走向・傾斜が必要です。")
    check_no_duplicates(outcrops_xy(outcrop_attitudes))

    terrain, nodata, gt, proj, x_grid, y_grid = _read_dem_grid(dem_path)
    eps = 1e-6
    exp = float(power) / 2.0
    num_acc = np.zeros_like(x_grid, dtype=np.float64)
    den_acc = np.zeros_like(x_grid, dtype=np.float64)
    for x_i, y_i, z_i, strike_deg, dip_deg in outcrop_attitudes:
        nx, ny, nz = strike_dip_to_normal(float(strike_deg), float(dip_deg))
        dx = x_grid - float(x_i)
        dy = y_grid - float(y_i)
        plane_z = float(z_i) - (nx * dx + ny * dy) / nz
        w = 1.0 / np.power(dx * dx + dy * dy + eps, exp)
        num_acc += w * plane_z
        den_acc += w
    _mask_and_write_stratum(output_path, terrain, nodata, gt, proj, num_acc / den_acc)
    log_info(
        f"Created dip-constrained stratum raster ({len(outcrop_attitudes)} outcrops) at {output_path}"
    )
    return output_path




def _mask_and_write_stratum(output_path, terrain, nodata, gt, proj, z_stratum):
    """Mask NoData/NaN pixels and write the stratum GeoTIFF."""
    out_nodata = nodata if nodata is not None and not np.isnan(nodata) else -9999.0
    mask = np.isnan(z_stratum)
    if nodata is not None:
        mask |= np.isnan(terrain) if np.isnan(nodata) else (terrain == nodata)
    if mask.all():
        raise ValueError("計算範囲内に地層面を作成できる画素がありません。")
    z_stratum = np.where(mask, out_nodata, z_stratum)
    return _write_float_geotiff(output_path, z_stratum, gt, proj, nodata=out_nodata)












def clip_dem_to_extent(dem_path, extent, output_path, margin_pixels=2):
    """Cut the DEM to ``(xmin, ymin, xmax, ymax)`` plus a pixel margin."""
    ds = gdal.Open(dem_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Unable to open DEM raster: {dem_path}")
    gt, cols, rows = ds.GetGeoTransform(), ds.RasterXSize, ds.RasterYSize
    xmin, ymin, xmax, ymax = (float(v) for v in extent)
    col0 = max(int(np.floor((xmin - gt[0]) / gt[1])) - margin_pixels, 0)
    col1 = min(int(np.ceil((xmax - gt[0]) / gt[1])) + margin_pixels, cols)
    row0 = max(int(np.floor((ymax - gt[3]) / gt[5])) - margin_pixels, 0)
    row1 = min(int(np.ceil((ymin - gt[3]) / gt[5])) + margin_pixels, rows)
    overlaps = (
        xmax > gt[0]
        and xmin < gt[0] + cols * gt[1]
        and ymin < gt[3]
        and ymax > gt[3] + rows * gt[5]
    )
    if not overlaps or col1 - col0 < 2 or row1 - row0 < 2:
        raise ValueError("指定した範囲が DEM の外か、小さすぎます。")
    out = gdal.Translate(output_path, ds, srcWin=[col0, row0, col1 - col0, row1 - row0])
    if out is None:
        raise RuntimeError("DEM の切り抜きに失敗しました。")
    out = None
    ds = None
    return output_path




def _clip_lines(path, extent, output_path):
    xmin, ymin, xmax, ymax = (float(v) for v in extent)
    crs = QgsVectorLayer(path, "tmp", "ogr").crs()
    return processing.run(
        "native:extractbyextent",
        {
            "INPUT": path,
            "EXTENT": QgsReferencedRectangle(QgsRectangle(xmin, ymin, xmax, ymax), crs),
            "CLIP": True,
            "OUTPUT": output_path,
        },
    )["OUTPUT"]






def compute_delta_z_raster(dem_path, stratum_path, output_delta_path):
    """Compute elevation difference raster DeltaZ = Z_terrain - Z_stratum."""
    terrain, nodata, gt, proj, _, _ = _read_dem_grid(dem_path)
    stratum, s_nodata, _, _, _, _ = _read_dem_grid(stratum_path)

    out_nodata = nodata if nodata is not None else -9999.0
    delta_z = terrain - stratum

    if nodata is not None:
        t_mask = np.isnan(terrain) if np.isnan(nodata) else (terrain == nodata)
        delta_z = np.where(t_mask, out_nodata, delta_z)
    if s_nodata is not None:
        s_mask = np.isnan(stratum) if np.isnan(s_nodata) else (stratum == s_nodata)
        delta_z = np.where(s_mask, out_nodata, delta_z)

    _write_float_geotiff(output_delta_path, delta_z, gt, proj, nodata=out_nodata)
    return output_delta_path


def extract_stratum_contours_and_boundary(
    dem_path,
    stratum_path,
    output_dir=None,
    contour_interval=10.0,
    model_name="hypothesis",
    extent=None,
    load_layers=True,
):
    """Extract stratum structure contours and geological boundary (DeltaZ = 0).

    Args:
        dem_path (str): Path to terrain DEM GeoTIFF.
        stratum_path (str): Path to stratum elevation GeoTIFF.
        output_dir (str, optional): Directory for output files.
        contour_interval (float): Stratum contour interval in meters.
        model_name (str): Name used for layer naming.

    Returns:
        dict: Keys 'delta_z_path', 'stratum_contours_path', 'boundary_path',
              'stratum_contours_layer', 'boundary_layer'.
    """
    work_dir = output_dir or tempfile.mkdtemp(prefix="geol_struct_")
    os.makedirs(work_dir, exist_ok=True)

    model_name = safe_stem(model_name)  # typed by the user or read from a trial file
    delta_z_path = os.path.join(work_dir, f"{model_name}_delta_z.tif")
    stratum_contours_path = os.path.join(work_dir, f"{model_name}_stratum_contours.gpkg")
    boundary_path = os.path.join(work_dir, f"{model_name}_boundary.gpkg")

    compute_delta_z_raster(dem_path, stratum_path, delta_z_path)

    exact_inputs = []  # temporary VRTs, only inputs of the two runs below

    def exact(path):
        vrt = with_exact_range(path)
        exact_inputs.append(os.path.dirname(vrt))
        return vrt

    try:
        sc_res = processing.run(
            "gdal:contour",
            {
                "INPUT": exact(stratum_path),
                "BAND": 1,
                "INTERVAL": float(contour_interval),
                "FIELD_NAME": "STRAT_ELEV",
                "CREATE_3D": False,
                "IGNORE_NODATA": False,
                "NODATA": None,
                "OFFSET": 0.0,
                "EXTRA": "",
                "OPTIONS": "",
                "OUTPUT": stratum_contours_path,
            },
        )

        # Extract only level 0 (DeltaZ = 0) using GDAL -fl 0
        bd_res = processing.run(
            "gdal:contour",
            {
                "INPUT": exact(delta_z_path),
                "BAND": 1,
                "INTERVAL": 1000000.0,
                "FIELD_NAME": "DELTA_Z",
                "CREATE_3D": False,
                "IGNORE_NODATA": False,
                "NODATA": None,
                "OFFSET": 0.0,
                "EXTRA": "-fl 0",
                "OPTIONS": "",
                "OUTPUT": boundary_path,
            },
        )
    except Exception as exc:
        log_error("Failed to extract stratum contours or boundary", exc)
        raise
    finally:
        for folder in exact_inputs:
            shutil.rmtree(folder, ignore_errors=True)

    contours_out = sc_res["OUTPUT"]
    if extent is not None:
        contours_out = _clip_lines(
            contours_out, extent, os.path.join(work_dir, f"{model_name}_stratum_clip.gpkg")
        )
    boundary_out = bd_res["OUTPUT"]
    if extent is not None:
        boundary_out = _clip_lines(
            boundary_out, extent, os.path.join(work_dir, f"{model_name}_boundary_clip.gpkg")
        )

    result = {
        "delta_z_path": delta_z_path,
        "stratum_contours_path": contours_out,
        "boundary_path": boundary_out,
    }
    if load_layers:
        return load_stratum_contour_layers(result, model_name)
    return result


def load_stratum_contour_layers(result, model_name="hypothesis", style=None):
    """Load and style stratum contour and boundary vector layers on the main thread.

    ``style`` is a trial's ``"style"`` entry (its line colours); None keeps the defaults.
    """
    contour_colour, boundary_colour = trial_colours({"style": style})
    sc_layer = QgsVectorLayer(
        result["stratum_contours_path"], f"Stratum_Contours_{model_name}", "ogr"
    )
    bd_layer = QgsVectorLayer(
        result["boundary_path"], f"Geologic_Boundary_{model_name}", "ogr"
    )

    if sc_layer.isValid():
        style_stratum_contours(sc_layer, contour_colour)
        sc_layer.triggerRepaint()

    if bd_layer.isValid():
        style_boundary(bd_layer, boundary_colour)
        bd_layer.triggerRepaint()

    return {
        **result,
        "stratum_contours_layer": sc_layer,
        "boundary_layer": bd_layer,
    }


def register_hypothesis_group(
    group_name,
    stratum_contours_layer,
    boundary_layer,
    project=None,
    extra_layers=(),
    model_name=None,
):
    """Create a layer group for a hypothesis, inside its model group if named."""
    proj = project or QgsProject.instance()
    root = proj.layerTreeRoot()

    existing = root.findGroup(group_name)
    if existing is not None:
        root.removeChildNode(existing)

    grp = trial_groups.add_trial_group(root, group_name)
    # Points are drawn above the lines, attitude marks above the points.
    points = sorted(
        (layer for layer in extra_layers if layer.name().startswith(("Attitudes_", "Outcrops_"))),
        key=lambda layer: not layer.name().startswith("Attitudes_"),
    )
    for layer in points:
        proj.addMapLayer(layer, False)
        grp.addLayer(layer)
    _fold_duplicate_marks(proj, grp, points)
    extra_layers = [layer for layer in extra_layers if layer not in points]
    if boundary_layer is not None and boundary_layer.isValid():
        proj.addMapLayer(boundary_layer, False)
        grp.addLayer(boundary_layer)
    if stratum_contours_layer is not None and stratum_contours_layer.isValid():
        proj.addMapLayer(stratum_contours_layer, False)
        grp.addLayer(stratum_contours_layer)
    for layer in extra_layers:
        proj.addMapLayer(layer, False)
        grp.addLayer(layer)

    trial_groups.collapse_other_trials(root, grp)
    return grp


def _fold_duplicate_marks(project, group, points):
    """Switch off a trial's readings while the outcrop layer already shows them.

    A layer with a flagged reading stays on: its orange marks ask to be checked.
    """
    from . import map_layers, outcrop_points

    entered = map_layers.managed_layer(map_layers.ENTERED_PROPERTY, project)
    node = project.layerTreeRoot().findLayer(entered.id()) if entered is not None else None
    if node is None or not node.isVisible():
        return
    for layer in points:
        flagged = layer.fields().indexFromName("flag") >= 0 and any(
            f["flag"] != outcrop_points.FLAG_OK for f in layer.getFeatures()
        )
        if not flagged:
            group.findLayer(layer.id()).setItemVisibilityChecked(False)


def _bilinear_sample(array, nodata, gt, xs, ys):
    """Bilinearly sample a north-up raster array at world coordinates (xs, ys)."""
    rows, cols = array.shape
    c_flt = (xs - gt[0]) / gt[1] - 0.5
    r_flt = (ys - gt[3]) / gt[5] - 0.5

    out = np.full(xs.shape, np.nan, dtype=np.float64)
    for idx in range(len(xs)):
        c = c_flt[idx]
        r = r_flt[idx]
        if c < 0.0 or c > cols - 1 or r < 0.0 or r > rows - 1:
            continue
        c0 = int(math.floor(c))
        r0 = int(math.floor(r))
        c1 = min(c0 + 1, cols - 1)
        r1 = min(r0 + 1, rows - 1)
        dc = c - c0
        dr = r - r0
        vals = np.array(
            [array[r0, c0], array[r0, c1], array[r1, c0], array[r1, c1]],
            dtype=np.float64,
        )
        if nodata is not None:
            if np.isnan(nodata):
                if np.any(np.isnan(vals)):
                    continue
            elif np.any(vals == nodata):
                continue
        out[idx] = (
            vals[0] * (1.0 - dc) * (1.0 - dr)
            + vals[1] * dc * (1.0 - dr)
            + vals[2] * (1.0 - dc) * dr
            + vals[3] * dc * dr
        )
    return out


def extract_cross_section_profile(
    dem_path,
    stratum_path,
    start_xy,
    end_xy,
    num_samples=100,
):
    """Sample terrain and stratum elevation profiles along a 2-point section line.

    Args:
        dem_path (str): Path to terrain DEM GeoTIFF.
        stratum_path (str): Path to stratum elevation GeoTIFF.
        start_xy (tuple[float, float]): Section start (x1, y1) in map units.
        end_xy (tuple[float, float]): Section end (x2, y2) in map units.
        num_samples (int): Number of sample points along the line (default 100).

    Returns:
        dict: Keys ``distances``, ``x``, ``y``, ``z_terrain``, ``z_stratum``,
              ``delta_z``, and ``zero_crossings`` (list of interpolated DeltaZ=0 points).
    """
    if num_samples < 2:
        raise ValueError("num_samples must be at least 2.")

    terrain, t_nodata, gt, _, _, _ = _read_dem_grid(dem_path)
    stratum, s_nodata, s_gt, _, _, _ = _read_dem_grid(stratum_path)

    x1, y1 = float(start_xy[0]), float(start_xy[1])
    x2, y2 = float(end_xy[0]), float(end_xy[1])
    t = np.linspace(0.0, 1.0, int(num_samples))
    xs = x1 + t * (x2 - x1)
    ys = y1 + t * (y2 - y1)
    total_len = math.hypot(x2 - x1, y2 - y1)
    distances = t * total_len

    z_terrain = _bilinear_sample(terrain, t_nodata, gt, xs, ys)
    z_stratum = _bilinear_sample(stratum, s_nodata, s_gt, xs, ys)
    delta_z = z_terrain - z_stratum

    zero_crossings = []
    for i in range(len(delta_z) - 1):
        d0, d1 = delta_z[i], delta_z[i + 1]
        if np.isnan(d0) or np.isnan(d1):
            continue
        if d0 == 0.0:
            zero_crossings.append(
                {
                    "distance": float(distances[i]),
                    "x": float(xs[i]),
                    "y": float(ys[i]),
                    "z_terrain": float(z_terrain[i]),
                    "z_stratum": float(z_stratum[i]),
                }
            )
        elif (d0 < 0.0 < d1) or (d0 > 0.0 > d1):
            frac = -d0 / (d1 - d0)
            zt = float(z_terrain[i] + frac * (z_terrain[i + 1] - z_terrain[i]))
            zs = float(z_stratum[i] + frac * (z_stratum[i + 1] - z_stratum[i]))
            zero_crossings.append(
                {
                    "distance": float(distances[i] + frac * (distances[i + 1] - distances[i])),
                    "x": float(xs[i] + frac * (xs[i + 1] - xs[i])),
                    "y": float(ys[i] + frac * (ys[i + 1] - ys[i])),
                    "z_terrain": zt,
                    "z_stratum": zs,
                }
            )

    return {
        "distances": distances,
        "x": xs,
        "y": ys,
        "z_terrain": z_terrain,
        "z_stratum": z_stratum,
        "delta_z": delta_z,
        "zero_crossings": zero_crossings,
    }
















