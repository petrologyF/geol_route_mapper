# -*- coding: utf-8 -*-
"""Stream lines from a DEM, with NumPy, GDAL/OGR and the standard library only.

Steps:

1. D8 flow: each cell drains to its steepest lower neighbour (NoData is never
   entered). A cell with no lower neighbour is a pit.
2. Pits are routed out, not filled cell by cell: every cell gets the label of
   the pit it drains to (pointer jumping), the basins are joined by their lowest
   pass, and a priority flood over the basins (``heapq``, one entry per basin
   pair) finds where each basin spills. A cell on the edge of the grid or next
   to NoData can always spill out. The path from the spill cell down to the
   pit is then reversed, so the water crosses the pit to the spill point. Flat
   cells are one-cell basins, flooded in order from the outlet, so a flat
   drains towards its outlet.
3. Flow accumulation in topological order (cells whose donors are all done,
   one vectorised step at a time).
4. Stream cells: catchment area at least the threshold, on terrain at least
   ``min_slope`` degrees steep (the raw DEM, as ``numpy.gradient``), so a
   plain gets no stream lines. On a 1 m DEM the floor of a mountain stream is
   often locally flat, so along each stream a flat gap shorter than
   ``MIN_RUN_M`` between steep parts is kept, and then a steep piece shorter
   than that is dropped: one flat cell does not cut a stream, and no crumbs
   are left on a plain.
5. Lines from each head and each confluence down to the next confluence or the
   end, thinned by one cell (Douglas-Peucker) and written with OGR.
"""

import heapq
import math
import os

import numpy as np
from osgeo import gdal, ogr, osr

STREAM_THRESHOLD_HA = 5.0  # catchment area of the smallest stream (1 ha = 10,000 m2)
STREAM_MIN_SLOPE = 2.0  # degrees; flatter cells get no stream
MIN_RUN_M = 20.0  # flat gaps and lone pieces shorter than this along a stream are evened out
AREA_FIELD = "AREA_HA"

# Row and column steps of the eight neighbours.
_STEPS = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))


def _shifted(array, dy, dx, fill):
    """``array`` moved so that cell (r, c) holds the value of (r + dy, c + dx)."""
    rows, cols = array.shape
    out = np.full(array.shape, fill, dtype=array.dtype)
    out[max(0, -dy):rows - max(0, dy), max(0, -dx):cols - max(0, dx)] = array[
        max(0, dy):rows - max(0, -dy), max(0, dx):cols - max(0, -dx)
    ]
    return out


def _steepest_receivers(z, valid, dx, dy):
    """D8 receivers (flat indices; a pit or NoData cell drains to itself) and the edge mask."""
    cols = z.shape[1]
    index = np.arange(z.size, dtype=np.int64).reshape(z.shape)
    high = np.where(valid, z, np.inf)
    best = np.zeros(z.shape)
    receivers = index.copy()
    edge = np.zeros(z.shape, bool)  # touches the grid edge or NoData
    for sr, sc in _STEPS:
        neighbour_valid = _shifted(valid, sr, sc, False)
        edge |= ~neighbour_valid
        with np.errstate(invalid="ignore"):  # inf - inf on NoData
            drop = (high - _shifted(high, sr, sc, np.inf)) / math.hypot(sr * dy, sc * dx)
        better = neighbour_valid & (drop > best)
        best = np.where(better, drop, best)
        receivers = np.where(better, index + sr * cols + sc, receivers)
    edge &= valid
    receivers[~valid] = index[~valid]
    return receivers.ravel(), edge.ravel()


def _pit_labels(receivers):
    """The pit each cell drains to (pointer jumping)."""
    root = receivers.copy()
    while True:
        nxt = root[root]
        if np.array_equal(nxt, root):
            return root
        root = nxt


def _basin_edges(z, valid, basin, cols):
    """Lowest pass between each pair of touching basins.

    Returns ``(a, b, height, cell_a, cell_b)`` arrays, one entry per pair; the
    height of a pass is the higher of its two cells.
    """
    flat_z = z.ravel()
    flat_valid = valid.ravel()
    rows = z.size // cols
    parts = []
    for sr, sc in ((0, 1), (1, -1), (1, 0), (1, 1)):  # each neighbour pair once
        r, c = np.mgrid[max(0, -sr):rows - max(0, sr), max(0, -sc):cols - max(0, sc)]
        here = (r * cols + c).ravel()
        there = here + sr * cols + sc
        keep = flat_valid[here] & flat_valid[there] & (basin[here] != basin[there])
        parts.append((here[keep], there[keep]))
    cell_a = np.concatenate([p[0] for p in parts])
    cell_b = np.concatenate([p[1] for p in parts])
    height = np.maximum(flat_z[cell_a], flat_z[cell_b])
    a, b = basin[cell_a], basin[cell_b]
    swap = a > b
    a, b = np.where(swap, b, a), np.where(swap, a, b)
    cell_a, cell_b = np.where(swap, cell_b, cell_a), np.where(swap, cell_a, cell_b)
    count = int(basin.max()) + 1 if basin.size else 0
    key = a * count + b
    order = np.lexsort((height, key))
    key = key[order]
    first = np.ones(key.size, bool)
    first[1:] = key[1:] != key[:-1]
    pick = order[first]
    return a[pick], b[pick], height[pick], cell_a[pick], cell_b[pick]


def _route_pits(z, valid, receivers, edge, cols):
    """Receivers with every pit drained out through its spill point (see the module notes)."""
    flat_z = z.ravel()
    index = np.arange(z.size, dtype=np.int64)
    pits = np.flatnonzero((receivers == index) & valid.ravel())
    root = _pit_labels(receivers)
    basin_of_pit = np.full(z.size, -1, dtype=np.int64)
    basin_of_pit[pits] = np.arange(pits.size)
    basin = basin_of_pit[root]  # -1 on NoData
    count = pits.size
    if count == 0:
        return receivers

    a, b, height, cell_a, cell_b = _basin_edges(z, valid, basin, cols)
    # Both directions, grouped by the basin they leave.
    src = np.concatenate([a, b])
    dst = np.concatenate([b, a])
    src_cell = np.concatenate([cell_a, cell_b])
    dst_cell = np.concatenate([cell_b, cell_a])
    heights = np.concatenate([height, height])
    order = np.argsort(src, kind="stable")
    dst, src_cell, dst_cell, heights = dst[order], src_cell[order], dst_cell[order], heights[order]
    start = np.searchsorted(src[order], np.arange(count + 1)).tolist()
    dst, src_cell, dst_cell, heights = dst.tolist(), src_cell.tolist(), dst_cell.tolist(), heights.tolist()

    # Spilling out of the grid: from each edge cell, at its own height.
    heap = []
    seq = 0
    for cell in np.flatnonzero(edge).tolist():
        heap.append((float(flat_z[cell]), seq, int(basin[cell]), cell, -1))
        seq += 1
    heapq.heapify(heap)
    done = bytearray(count)
    spill_in = [0] * count  # cell of the basin the water leaves through
    spill_out = [0] * count  # cell it goes to (-1: out of the grid)
    while heap:
        _, _, here, cell_in, cell_out = heapq.heappop(heap)
        if done[here]:
            continue
        done[here] = 1
        spill_in[here], spill_out[here] = cell_in, cell_out
        for k in range(start[here], start[here + 1]):
            there = dst[k]
            if not done[there]:
                # Leaving ``there`` into ``here`` through the pass of the pair.
                heapq.heappush(heap, (heights[k], seq, there, dst_cell[k], src_cell[k]))
                seq += 1

    routed = receivers.copy()
    old = receivers.tolist()
    for here in range(count):
        if not done[here]:
            continue
        cell = spill_in[here]
        path = [cell]
        while old[cell] != cell:
            cell = old[cell]
            path.append(cell)
        for upper, lower in zip(path, path[1:]):
            routed[lower] = upper  # reversed: from the pit back up to the spill cell
        out = spill_out[here]
        routed[path[0]] = path[0] if out < 0 else out
    return routed


def flow_accumulation(z, valid=None, dx=1.0, dy=1.0):
    """D8 receivers with the pits routed out, and the number of cells draining through each cell.

    Args:
        z (numpy.ndarray): Elevations (2-D).
        valid (numpy.ndarray, optional): False on NoData cells; default: finite cells.
        dx, dy (float): Cell size (map units).

    Returns:
        tuple: ``(receivers, accumulation)`` as flat arrays; a cell that drains
        out of the grid, and every NoData cell, is its own receiver. NoData
        cells have accumulation 0.
    """
    z = np.asarray(z, dtype=np.float64)
    valid = np.isfinite(z) if valid is None else (np.asarray(valid, bool) & np.isfinite(z))
    cols = z.shape[1]
    receivers, edge = _steepest_receivers(z, valid, abs(dx), abs(dy))
    receivers = _route_pits(z, valid, receivers, edge, cols)

    flat_valid = valid.ravel()
    index = np.arange(z.size, dtype=np.int64)
    moving = flat_valid & (receivers != index)
    accumulation = flat_valid.astype(np.int64)
    pending = np.bincount(receivers[moving], minlength=z.size)
    front = np.flatnonzero(flat_valid & (pending == 0))
    while front.size:
        front = front[moving[front]]
        if not front.size:
            break
        targets = receivers[front]
        np.add.at(accumulation, targets, accumulation[front])
        np.subtract.at(pending, targets, 1)
        targets = np.unique(targets)
        front = targets[pending[targets] == 0]
    return receivers, accumulation


def slope_degrees(z, valid, dx, dy):
    """Slope of each cell in degrees (NaN next to NoData)."""
    z = np.where(valid, np.asarray(z, dtype=np.float64), np.nan)
    if min(z.shape) < 2:
        return np.zeros(z.shape)
    dz_dy, dz_dx = np.gradient(z, abs(dy), abs(dx))
    return np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))


def _even_out_runs(lines, keep, cells):
    """``keep`` with short flat gaps filled, then short kept pieces dropped, along each line.

    A gap counts only between two kept parts (not at a head or an end).
    """
    keep = keep.copy()
    for fill in (True, False):
        for line in lines:
            flags = keep[line]
            change = np.flatnonzero(flags[1:] != flags[:-1]) + 1
            bounds = [0, *change.tolist(), len(line)]
            for a, b in zip(bounds[:-1], bounds[1:]):
                if b - a >= cells or bool(flags[a]) == fill:
                    continue
                if fill and (a == 0 or b == len(line)):
                    continue
                keep[line[a:b]] = fill
    return keep


def trace_lines(receivers, stream):
    """Stream cells as lines of flat indices, split at confluences.

    A line runs from a head or a confluence down to the next confluence (which
    it includes, so the network stays joined) or to its last stream cell.
    """
    stream = np.asarray(stream, bool).ravel()
    index = np.arange(stream.size, dtype=np.int64)
    down = np.where(stream & stream[receivers] & (receivers != index), receivers, -1)
    donors = np.bincount(down[down >= 0], minlength=stream.size)
    down_list = down.tolist()
    donors_list = donors.tolist()
    lines = []
    for cell in np.flatnonzero(stream & (donors != 1)).tolist():
        line = [cell]
        nxt = down_list[cell]
        while nxt >= 0:
            line.append(nxt)
            if donors_list[nxt] != 1:
                break
            nxt = down_list[nxt]
        lines.append(line)
    return lines


def extract_streams(
    dem_path,
    out_path,
    threshold_ha=STREAM_THRESHOLD_HA,
    min_slope=STREAM_MIN_SLOPE,
    layer_name="streams",
):
    """Write the stream lines of a metre-based DEM into a new GeoPackage.

    Args:
        dem_path (str): DEM in a projected CRS (metres).
        out_path (str): Output ``.gpkg``.
        threshold_ha (float): Smallest catchment area of a stream, in hectares.
            An area, so the network does not change with the cell size.
        min_slope (float): Cells flatter than this (degrees) get no stream; 0 keeps all.
        layer_name (str): Layer name in the GeoPackage.

    Returns:
        int: Number of lines written (the file is made even when it is 0).

    Raises:
        ValueError: The threshold is not positive.
        RuntimeError: The DEM cannot be read.
    """
    if not threshold_ha or threshold_ha <= 0:
        raise ValueError("沢の集水面積閾値は 0 より大きくしてください。")
    source = gdal.Open(dem_path)
    if source is None:
        raise RuntimeError(f"DEM を読めません: {dem_path}")
    band = source.GetRasterBand(1)
    z = band.ReadAsArray().astype(np.float64)
    nodata = band.GetNoDataValue()
    valid = np.isfinite(z)
    if nodata is not None:
        valid &= z != nodata
    gt = source.GetGeoTransform()
    dx, dy = abs(gt[1]), abs(gt[5])
    wkt = source.GetProjection()
    source = band = None

    receivers, accumulation = flow_accumulation(z, valid, dx, dy)
    cell_area = dx * dy
    stream = valid.ravel() & (accumulation * cell_area >= threshold_ha * 10000.0)
    if min_slope and min_slope > 0:
        steep = np.nan_to_num(slope_degrees(z, valid, dx, dy), nan=-1.0).ravel() >= min_slope
        run = max(1, int(round(MIN_RUN_M / max(dx, dy))))
        stream = _even_out_runs(trace_lines(receivers, stream), stream & steep, run)
    lines = trace_lines(receivers, stream)

    srs = osr.SpatialReference()
    if wkt:
        srs.ImportFromWkt(wkt)
    if os.path.exists(out_path):
        ogr.GetDriverByName("GPKG").DeleteDataSource(out_path)
    target = ogr.GetDriverByName("GPKG").CreateDataSource(out_path)
    if target is None:
        raise RuntimeError(f"沢のファイルを作れません: {out_path}")
    layer = target.CreateLayer(layer_name, srs=srs, geom_type=ogr.wkbLineString)
    layer.CreateField(ogr.FieldDefn(AREA_FIELD, ogr.OFTReal))
    cols = z.shape[1]
    tolerance = max(dx, dy)  # one cell: removes the D8 stair steps
    written = 0
    layer.StartTransaction()
    for line in lines:
        if len(line) < 2:
            continue
        cells = np.asarray(line)
        xs = gt[0] + (cells % cols + 0.5) * gt[1] + (cells // cols + 0.5) * gt[2]
        ys = gt[3] + (cells % cols + 0.5) * gt[4] + (cells // cols + 0.5) * gt[5]
        geometry = ogr.Geometry(ogr.wkbLineString)
        for x, y in zip(xs.tolist(), ys.tolist()):
            geometry.AddPoint_2D(x, y)
        geometry = geometry.Simplify(tolerance)
        if geometry is None or geometry.IsEmpty():
            continue
        feature = ogr.Feature(layer.GetLayerDefn())
        feature.SetField(0, round(float(accumulation[line[-1]]) * cell_area / 10000.0, 4))
        feature.SetGeometry(geometry)
        layer.CreateFeature(feature)
        written += 1
    layer.CommitTransaction()
    target.FlushCache()
    layer = target = None
    return written
