# -*- coding: utf-8 -*-
"""Cutting of several contact surfaces by unconformities and faults (NumPy only, no Qt).

Every contact is still modelled alone, as one surface (``core/models``). This module sits
after those fits: from the stratigraphy (``core/stratigraphy.py``) it decides which surface
cuts which, then masks the elevation and ``DeltaZ`` rasters so that contours and boundary
lines stop where a surface is cut.

Rules (the ``priority`` of an unconformity or a fault is the time of the event: a larger
number is a later event, and it cuts what is older):

* **Unconformity** ``U`` (units ``upper``, ``lower`` by ``order``). A target ``T`` is kept only
  where it lies on its own side of ``U``: ``S_T <= S_U`` if ``T`` is below ``U`` (older), and
  ``S_T >= S_U`` if above. The side of a conformable contact comes from the ``order`` of its
  two units, never from its ``priority`` (a stale ``priority > 0`` on a conformable contact is
  ignored). A contact whose units lie on both sides of ``U`` is refused. Between cutting
  contacts only the ``priority`` is compared: ``T`` is a target of ``U`` when
  ``priority(T) < priority(U)``; a fault has no side by units, so it is below ``U`` then.
* **Fault** ``F`` splits only what is older than itself into two blocks: a fault or an
  unconformity with a smaller ``priority``, and a conformable contact unless it lies above an
  unconformity that is later than ``F``. Several faults are applied by descending ``priority``.
  A target is fitted block by block, from the outcrops of that block (a row is placed by
  ``sign(z_outcrop - S_F(x, y))``, with the outcrop's own ``z``). A block short of a boundary
  point or a reading takes the whole-contact surface instead, with a warning. Nothing is
  restored (no throw is removed): the offset is whatever the two blocks give. The pixels
  where ``sign(DeltaZ_F)`` flips against a neighbour are set to no-data, so lines stop at the
  fault; the fault's own ``DeltaZ`` (for its trace) is not masked by its own band.
* ``none`` contacts take no part. Contacts whose bedding reads as overturned are left out
  (``reversed_labels``) with a warning.

Readings: an ``unconformable`` or ``fault`` contact is fitted from the rows of its own label
only (``U``, ``F1``); the dips of the units around it are not mixed in, because they follow
the other surfaces. A conformable contact uses the readings of its two units.

Checks (duplicate ``priority`` among cutting contacts, an unconformity that does not
separate two units, a contact across an unconformity) are made in ``plan_cuts``, not in
``stratigraphy.normalise``, so a stratigraphy can still be edited freely.
"""

import numpy as np

from .boundary_rows import KIND_BOUNDARY, KIND, LABEL, X, Y, Z, has_attitude, normalise_rows
from .stratigraphy import CONFORMABLE, CUTTING, FAULT, NONE, UNCONFORMABLE


# ----------------------------------------------------------------------
# Plan
# ----------------------------------------------------------------------
def _side(contact, upper_order, lower_order, orders):
    """``"below"``, ``"above"`` or None (straddles) for a contact against an unconformity."""
    found = [orders[u] for u in contact["units"] if u in orders]
    if len(set(contact["units"])) != 2 or len(found) != 2:
        return "unknown"
    if min(found) >= lower_order:
        return "below"
    if max(found) <= upper_order:
        return "above"
    return None


def plan_cuts(strat, reversed_labels=()):
    """What cuts what, and what is wrong.

    Returns a dict: ``cuts`` (``{"target", "by", "side"}`` for unconformities), ``splits``
    (``{"fault", "target"}``: the fault divides the target into blocks), ``faults`` (labels,
    descending ``priority``), ``skipped`` (``none`` contacts), ``excluded`` (overturned),
    ``errors`` and ``warnings`` (Japanese strings). Nothing is raised: with ``errors`` the
    plan must not be run.
    """
    orders = {u["label"]: u["order"] for u in strat["units"]}
    plan = {"cuts": [], "splits": [], "faults": [], "skipped": [], "excluded": [], "errors": [], "warnings": []}
    active = _sort_contacts(plan, strat["contacts"], set(reversed_labels))
    errors = plan["errors"]

    cutting = [c for c in active if c["relation"] in CUTTING]
    _check_priorities(cutting, errors)
    unconformities = [c for c in cutting if c["relation"] == UNCONFORMABLE]
    faults = sorted((c for c in cutting if c["relation"] == FAULT), key=lambda c: -c["priority"])
    plan["faults"] = [c["label"] for c in faults]
    bounds = _unconformity_bounds(unconformities, orders, errors)

    for cutter in unconformities:
        if cutter["label"] not in bounds:
            continue
        upper, lower = bounds[cutter["label"]]
        for target in active:
            if target["label"] != cutter["label"]:
                _unconformity_target(plan, cutter, target, upper, lower, orders)
    for fault in faults:
        for target in active:
            if target["label"] != fault["label"] and _is_older(target, fault, unconformities, bounds, orders, errors):
                plan["splits"].append({"fault": fault["label"], "target": target["label"]})
    plan["errors"] = list(dict.fromkeys(errors))
    return plan


def _sort_contacts(plan, contacts, reversed_labels):
    """The contacts that take part; ``none`` ones go to ``skipped`` and overturned ones to ``excluded``."""
    active = []
    for contact in contacts:
        label = contact["label"]
        if contact["relation"] == NONE:
            plan["skipped"].append(label)
        elif label in reversed_labels:
            plan["excluded"].append(label)
            plan["warnings"].append(f"境界「{label}」は逆転が疑われるため、切断の計算から除きました。")
        else:
            active.append(contact)
    return active


def _check_priorities(cutting, errors):
    """One error for each cutting contact whose ``priority`` an earlier one already has."""
    seen = {}
    for contact in cutting:
        other = seen.setdefault(contact["priority"], contact["label"])
        if other != contact["label"]:
            errors.append(f"切断順（priority）{contact['priority']} が「{other}」と「{contact['label']}」で重複しています。")


def _unconformity_bounds(unconformities, orders, errors):
    """``{label: (upper, lower)}`` order numbers of the two units each unconformity divides."""
    bounds = {}
    for contact in unconformities:
        units = list(dict.fromkeys(contact["units"]))
        if len(units) != 2 or any(u not in orders for u in units):
            errors.append(f"不整合「{contact['label']}」は、登録済みの 2 つの層を分ける必要があります。")
            continue
        bounds[contact["label"]] = (min(orders[u] for u in units), max(orders[u] for u in units))
    return bounds


def _unconformity_target(plan, cutter, target, upper, lower, orders):
    """Add the cut of ``target`` by ``cutter`` to the plan, or an error."""
    relation = target["relation"]
    if relation in CUTTING and target["priority"] > cutter["priority"]:
        return  # a later event: it cuts ``cutter`` (or splits it) instead
    if relation == FAULT:
        plan["cuts"].append({"target": target["label"], "by": cutter["label"], "side": "below"})
        return
    side = _side(target, upper, lower, orders)
    name = target["label"]
    if side == "unknown":
        plan["errors"].append(f"境界「{name}」の層が決まらないため、不整合「{cutter['label']}」の上下を判定できません。")
    elif side is None:
        plan["errors"].append(f"境界「{name}」は不整合「{cutter['label']}」をまたいでいます。")
    elif relation == UNCONFORMABLE and side != "below":
        plan["errors"].append(
            f"不整合「{name}」は「{cutter['label']}」より新しい層にあるのに、切断順が小さくなっています。"
        )
    else:
        plan["cuts"].append({"target": name, "by": cutter["label"], "side": side})


def _is_older(target, fault, unconformities, bounds, orders, errors):
    """True when ``target`` existed before ``fault`` (so the fault divides it)."""
    if target["relation"] in CUTTING:
        return target["priority"] < fault["priority"]
    for cutter in unconformities:
        if cutter["label"] not in bounds or cutter["priority"] <= fault["priority"]:
            continue
        side = _side(target, *bounds[cutter["label"]], orders)
        if side == "above":
            return False  # laid down after the fault, on a later unconformity
        if side in ("unknown", None):
            errors.append(f"境界「{target['label']}」は不整合「{cutter['label']}」との上下が決まりません。")
    return True


# ----------------------------------------------------------------------
# Rows and surfaces
# ----------------------------------------------------------------------
def contact_rows(contact, rows):
    """``(rows, attitude labels)`` used to fit one contact (see the module docstring)."""
    label = contact["label"]
    labels = [label] if contact["relation"] in CUTTING else list(contact["units"])
    chosen = [
        r for r in rows
        if (r[KIND] == KIND_BOUNDARY and r[LABEL] == label) or (has_attitude(r) and r[LABEL] in labels)
    ]
    return chosen, labels


class _Surface:
    """One contact's surface: whole, or one fit per block of the faults that divide it."""

    def __init__(self, splitters, parts):
        self.splitters = splitters  # surfaces of the dividing faults, descending priority
        self.parts = parts  # block code -> ``at(x, y)``

    def codes(self, x, y, z):
        """Block code of each point: bit ``i`` is set when the point is above splitter ``i``."""
        code = np.zeros(np.shape(z), dtype=int)
        for bit, splitter in enumerate(self.splitters):
            code |= (np.asarray(z) >= splitter.at(x, y, z)).astype(int) << bit
        return code

    def at(self, x, y, z):
        x, y, z = (np.asarray(v, dtype=float) for v in np.broadcast_arrays(x, y, z))
        if not self.splitters:
            return self.parts[0](x, y)
        code = self.codes(x, y, z)
        out = np.full(x.shape, np.nan)
        for key, evaluate in self.parts.items():
            mask = code == key
            if mask.any():
                out[mask] = evaluate(x[mask], y[mask])
        return out


def _fit_blocks(label, chosen, labels, splitters, grid, fit, warnings):
    """Fit a contact whole and, when faults divide it, once per block that the grid reaches."""
    X_, Y_, terrain = grid
    whole = fit(label, chosen, labels)
    if not splitters:
        return _Surface([], {0: whole}), 1
    surface = _Surface(splitters, {})
    finite = np.isfinite(terrain)
    pixel_codes = surface.codes(X_, Y_, terrain)
    row_codes = surface.codes(
        np.array([r[X] for r in chosen]), np.array([r[Y] for r in chosen]), np.array([r[Z] for r in chosen])
    )
    present = set(np.unique(pixel_codes[finite]).tolist())
    for key in range(1 << len(splitters)):
        parts = [r for r, code in zip(chosen, row_codes) if code == key]
        if key in present:
            surface.parts[key] = _fit_block(label, parts, labels, fit, whole, warnings, key)
        else:
            surface.parts[key] = whole
    return surface, len(present)


def _fit_block(label, parts, labels, fit, whole, warnings, key):
    has_anchor = any(r[KIND] == KIND_BOUNDARY and r[LABEL] == label for r in parts)
    has_reading = any(has_attitude(r) and r[LABEL] in labels for r in parts)
    if has_anchor and has_reading:
        try:
            return fit(label, parts, labels)
        except ValueError:
            pass
    warnings.append(f"境界「{label}」のブロック {key} は境界点か姿勢が足りないため、全体 1 面で代用しました。")
    return whole


# ----------------------------------------------------------------------
# Masks
# ----------------------------------------------------------------------
def unconformity_mask(surface, cutter, side):
    """Pixels where ``surface`` is on its own side of ``cutter`` (``"below"``: ``S <= S_U``).

    Where the cutting surface is undefined nothing is cut.
    """
    known = np.isfinite(cutter)
    with np.errstate(invalid="ignore"):
        ok = surface <= cutter if side == "below" else surface >= cutter
    return np.where(known, ok, True)


def fault_band(delta_z, neighbours=4):
    """Pixels whose ``sign(DeltaZ)`` differs from a neighbour's: the line is cut there.

    ``neighbours`` is 4 or 8. Resolution and dip do not matter: the band is wherever the
    sign flips, so a line of the cut surface can never cross it.
    """
    if neighbours not in (4, 8):
        raise ValueError("neighbours は 4 か 8 にしてください。")
    finite = np.isfinite(delta_z)
    positive = np.where(finite, delta_z >= 0, False)
    shifts = [(0, 1), (1, 0)] + ([(1, 1), (1, -1)] if neighbours == 8 else [])
    band = np.zeros(delta_z.shape, dtype=bool)
    for dy, dx in shifts:
        first, second = _pair_slices(delta_z.shape, dy, dx)
        flipped = finite[first] & finite[second] & (positive[first] != positive[second])
        band[first] |= flipped
        band[second] |= flipped
    return band


def _pair_slices(shape, dy, dx):
    """Index pairs of every pixel and its neighbour at ``(dy, dx)`` (``dy >= 0``)."""
    rows, cols = shape
    rows_a, rows_b = slice(0, rows - dy), slice(dy, rows)
    if dx >= 0:
        cols_a, cols_b = slice(0, cols - dx), slice(dx, cols)
    else:
        cols_a, cols_b = slice(-dx, cols), slice(0, cols + dx)
    return (rows_a, cols_a), (rows_b, cols_b)


# ----------------------------------------------------------------------
# Convex hull (to say how much of a result is extrapolated)
# ----------------------------------------------------------------------
def _hull(points):
    pts = sorted(set(map(tuple, points)))
    if len(pts) < 3:
        return None

    def half(seq):
        out = []
        for p in seq:
            while len(out) >= 2 and (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1]) - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0]) <= 0:
                out.pop()
            out.append(p)
        return out

    hull = half(pts)[:-1] + half(pts[::-1])[:-1]
    return hull if len(hull) >= 3 else None


def inside_hull(rows, x, y):
    """Boolean array: the points inside the convex hull of the rows' positions (all False if none)."""
    hull = _hull([(r[X], r[Y]) for r in rows])
    if hull is None:
        return np.zeros(np.shape(x), dtype=bool)
    inside = np.ones(np.shape(x), dtype=bool)
    for (x0, y0), (x1, y1) in zip(hull, hull[1:] + hull[:1]):
        inside &= (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0) >= -1e-9
    return inside


# ----------------------------------------------------------------------
# Units of the ground surface
# ----------------------------------------------------------------------
NO_UNIT = -1


def classify_units(terrain, strat, plan, surfaces):
    """Which unit crops out at every pixel.

    Args:
        terrain: 2-D ground elevation, NaN where the DEM has no data.
        surfaces: ``{contact label: 2-D elevation}`` as fitted, before any cut (with faults,
            each pixel already holds the value of its own block).

    Unconformities are tested from the latest one: ground on or above it belongs to the units
    above it, ground below goes on to the older events. Inside one such package the
    conformable contacts are walked from the youngest unit down, and the first contact the
    ground is on or above names the unit.

    Returns:
        ``(unit_grid, missing)``: the unit ``order`` per pixel (``NO_UNIT`` where the DEM has no
        data or a surface needed for the answer is unknown) and the sorted reasons for unknowns.
    """
    terrain = np.asarray(terrain, dtype=float)
    orders = {u["label"]: u["order"] for u in strat["units"]}
    grid = np.full(terrain.shape, NO_UNIT, dtype=np.int16)
    missing = set()
    if not orders:
        return grid, []
    pending = np.isfinite(terrain)
    top, bottom = 0, max(orders.values())
    for label, upper, lower in _unconformities_latest_first(strat, orders):
        surface = surfaces.get(label)
        if surface is None or label in plan["excluded"]:
            missing.add(f"不整合「{label}」の面がありません。")
            return grid, sorted(missing)
        unknown = pending & ~np.isfinite(surface)
        if unknown.any():
            missing.add(f"不整合「{label}」の面が定まらない範囲があります。")
        with np.errstate(invalid="ignore"):
            above = pending & (terrain >= surface)
        _walk_package(grid, above, terrain, strat, orders, surfaces, top, upper, missing)
        pending &= ~above & ~unknown
        top = lower
    _walk_package(grid, pending, terrain, strat, orders, surfaces, top, bottom, missing)
    return grid, sorted(missing)


def _unconformities_latest_first(strat, orders):
    """``(label, upper order, lower order)`` of the unconformities, latest event first."""
    found = [
        c for c in strat["contacts"]
        if c["relation"] == UNCONFORMABLE and len([u for u in c["units"] if u in orders]) == 2
    ]
    found.sort(key=lambda c: -c["priority"])
    return [(c["label"], *sorted(orders[u] for u in c["units"])) for c in found]


def _walk_package(grid, pixels, terrain, strat, orders, surfaces, top, bottom, missing):
    """Give ``pixels`` their unit among orders ``top`` to ``bottom`` (conformable contacts only)."""
    below = {}  # upper order -> (lower order, contact label); the nearest lower unit wins
    for contact in strat["contacts"]:
        if contact["relation"] != CONFORMABLE or len(contact["units"]) != 2:
            continue
        upper, lower = sorted(orders.get(u, NO_UNIT) for u in contact["units"])
        if top <= upper and lower <= bottom and (upper not in below or lower < below[upper][0]):
            below[upper] = (lower, contact["label"])
    pending, current = pixels.copy(), top
    while current < bottom and pending.any():
        if current not in below or surfaces.get(below[current][1]) is None:
            missing.add(f"順序 {current} の層の下位境界がないため、下の層を決められません。")
            return
        lower, label = below[current]
        surface = surfaces[label]
        with np.errstate(invalid="ignore"):
            here = pending & (terrain >= surface)
        grid[here] = current
        unknown = pending & ~np.isfinite(surface)
        if unknown.any():
            missing.add(f"境界「{label}」の面が定まらない範囲があります。")
        pending &= ~here & ~unknown
        current = lower
    grid[pending] = current


def unit_legend(unit_grid, terrain, strat):
    """Units youngest first with their pixel count and share of the ground that has data."""
    total = max(int(np.isfinite(terrain).sum()), 1)
    counts = [(u, int((unit_grid == u["order"]).sum())) for u in sorted(strat["units"], key=lambda u: u["order"])]
    return [
        {"id": u["order"], "label": u["label"], "colour": u.get("colour"), "pixels": n, "share": round(n / total, 4)}
        for u, n in counts
    ]


# ----------------------------------------------------------------------
# Composition
# ----------------------------------------------------------------------
def compose(terrain, x, y, rows, strat, fit, reversed_labels=(), neighbours=4):
    """Fit every contact, cut them by the plan and return masked rasters.

    Args:
        terrain, x, y: 2-D arrays (pixel ground elevation and pixel-centre coordinates);
            no-data in ``terrain`` is NaN.
        rows: outcrop rows (``[x, y, z, strike, dip, kind, label, ...]``).
        strat: the stratigraphy dict.
        fit: ``fit(label, rows, attitude_labels) -> at`` where ``at(x, y)`` gives the
            contact's elevation at flat arrays of points. It may raise ``ValueError``
            when the rows cannot give a surface.

    Returns:
        dict: ``plan``, ``warnings`` and ``contacts``: per label ``stratum`` and ``delta_z``
        (NaN where cut or missing), ``valid``, ``eroded`` (cut by an unconformity),
        ``band`` (union of the dividing faults' bands), ``blocks``, ``eroded_share``,
        ``outside_hull`` (valid pixels reached only by extrapolation) and its share; also
        ``unit_grid`` and ``unit_legend`` (see ``classify_units`` and ``unit_legend``).

    Raises:
        ValueError: the plan has errors (the messages, one per line).
    """
    plan = plan_cuts(strat, reversed_labels)
    if plan["errors"]:
        raise ValueError("\n".join(plan["errors"]))
    rows = normalise_rows(rows)
    terrain = np.asarray(terrain, dtype=float)
    contacts = {c["label"]: c for c in strat["contacts"]}
    warnings = list(plan["warnings"])
    surfaces, grids, used = _fit_all(plan, contacts, rows, (x, y, terrain), fit, warnings)

    out = {}
    for label, grid in grids.items():
        eroded = _eroded_mask(label, grid, grids, plan["cuts"], warnings)
        band = _band_mask(label, terrain, grids, plan["splits"], neighbours)
        out[label] = _contact_result(contacts[label], grid, terrain, eroded, band, surfaces[label][1], used[label], (x, y))
    units, missing = classify_units(terrain, strat, plan, grids)
    warnings.extend(f"地層ポリゴン: {reason}" for reason in missing)
    return {
        "plan": plan, "warnings": warnings, "contacts": out,
        "unit_grid": units, "unit_legend": unit_legend(units, terrain, strat),
    }


def _eroded_mask(label, grid, grids, cuts, warnings):
    """Pixels of contact ``label`` that an unconformity removes."""
    eroded = np.zeros(grid.shape, dtype=bool)
    for cut in (c for c in cuts if c["target"] == label):
        if cut["by"] not in grids:
            warnings.append(f"境界「{label}」を切る「{cut['by']}」の面がないため、切断を省きました。")
            continue
        eroded |= ~unconformity_mask(grid, grids[cut["by"]], cut["side"])
    return eroded


def _band_mask(label, terrain, grids, splits, neighbours):
    """Pixels of contact ``label`` that lie in the band of a fault that divides it."""
    band = np.zeros(terrain.shape, dtype=bool)
    for split in (s for s in splits if s["target"] == label and s["fault"] in grids):
        band |= fault_band(terrain - grids[split["fault"]], neighbours)
    return band


def _contact_result(contact, grid, terrain, eroded, band, blocks, used_rows, xy):
    """The masked rasters and shares of one contact (see ``compose``)."""
    base = np.isfinite(terrain) & np.isfinite(grid)
    valid = base & ~eroded & ~band
    inside = inside_hull(used_rows, *xy)
    return {
        "relation": contact["relation"],
        "stratum": np.where(valid, grid, np.nan),
        "delta_z": np.where(valid, terrain - grid, np.nan),
        "valid": valid,
        "eroded": base & eroded,
        "band": base & band,
        "blocks": blocks,
        "eroded_share": float((base & eroded).sum() / max(base.sum(), 1)),
        "outside_hull": valid & ~inside,
        "outside_hull_share": float((valid & ~inside).sum() / max(valid.sum(), 1)),
    }


def _fit_all(plan, contacts, rows, grid, fit, warnings):
    """Fit faults first (descending ``priority``: the later ones divide the earlier), then the rest."""
    x, y, terrain = grid
    order = list(plan["faults"]) + [
        label for label, c in contacts.items()
        if label not in plan["faults"] and label not in plan["skipped"] and label not in plan["excluded"]
    ]
    surfaces, grids, used = {}, {}, {}
    for label in order:
        contact = contacts[label]
        chosen, labels = contact_rows(contact, rows)
        if not any(r[KIND] == KIND_BOUNDARY and r[LABEL] == label for r in chosen):
            warnings.append(f"境界「{label}」の露頭がないため、計算から除きました。")
            continue
        splitters = [
            surfaces[s["fault"]][0] for s in plan["splits"]
            if s["target"] == label and s["fault"] in surfaces
        ]
        surface, blocks = _fit_blocks(label, chosen, labels, splitters, (x, y, terrain), fit, warnings)
        surfaces[label] = (surface, blocks)
        grids[label] = surface.at(x, y, terrain)
        used[label] = chosen
    return surfaces, grids, used
