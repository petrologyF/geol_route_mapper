# -*- coding: utf-8 -*-
"""Trial files: numbering, saving and loading ``trial_NN.json`` (schema v4)."""

import datetime
import json
import os
import re

from . import stratigraphy
from .models import get_model
from .utils import log_info

TRIAL_SCHEMA_VERSION = 4
# Fields of schema 1 and 2 that no longer exist.
_DROPPED_KEYS = ("outcrops", "dip_only_weight", "alpha_overlay", "intersections",
                 "trust_distance", "elev_min", "elev_max")
_DROPPED_PARAMS = ("alpha", "rbf_sigma", "regularization", "dip_only_attitudes")


def default_trials_dir():
    """Return the default directory for persisting trial JSON files (geol_trials/)."""
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(os.path.dirname(plugin_root), "geol_trials")


def next_trial_index(trials_dir, group_names=()):
    """Return a trial number unused by saved JSON files and by layer groups."""
    names = list(group_names)
    if os.path.isdir(trials_dir):
        names += os.listdir(trials_dir)
    pattern = re.compile(r"^(?:trial_(\d+)\.json$|(?:Trial|試行)_(\d+)_)", re.IGNORECASE)
    numbers = [int(m.group(1) or m.group(2)) for m in map(pattern.match, names) if m]
    return max(numbers, default=0) + 1


def normalize_trial_data(trial_data):
    """A schema-4 copy of ``trial_data`` (v1 to v3 are accepted).

    Older files have no ``stratigraphy``: it is inferred from every label in the rows (all
    contacts conformable). Raises ValueError for a trial that uses a model which no longer
    exists, or whose stored stratigraphy cannot be used.
    """
    payload = dict(trial_data)
    payload["schema_version"] = TRIAL_SCHEMA_VERSION
    # One key for the declination: west positive, 0 for a corrected clinometer.
    west = payload.pop("magnetic_declination_deg", None)
    if payload.get("declination_west_deg") is None:
        payload["declination_west_deg"] = float(west or 0.0)
    for key in _DROPPED_KEYS:
        payload.pop(key, None)
    params = dict(payload.get("params") or {})
    for key in _DROPPED_PARAMS:
        params.pop(key, None)
    payload["params"] = params
    if "mode" in payload:
        model = get_model(payload["mode"])  # refuses a model that no longer exists, even with no params
        if params:
            model.validate(params)
    payload["stratigraphy"] = _trial_stratigraphy(payload.get("stratigraphy"), params)
    payload.setdefault("trial_id", payload.get("group_name", ""))
    # Files written before the field existed were made in the panel.
    payload.setdefault("executed_by", "ui")
    return payload


def _trial_stratigraphy(stored, params):
    if stored is None:
        return stratigraphy.from_params(params)
    try:
        return stratigraphy.normalise(stored)
    except ValueError as exc:
        raise ValueError(f"試行 JSON の層序が不正です: {exc}") from exc


def save_trial_json(trial_data, trials_dir=None, trial_index=None):
    """Save trial parameters to ``trial_NN.json`` (UTF-8 / LF) and return its path."""
    out_dir = trials_dir or default_trials_dir()
    os.makedirs(out_dir, exist_ok=True)

    if trial_index is None:
        numbers = [
            int(m.group(1))
            for m in (re.match(r"^trial_(\d+)\.json$", name, re.IGNORECASE) for name in os.listdir(out_dir))
            if m
        ]
        trial_index = max(numbers, default=0) + 1

    payload = normalize_trial_data(trial_data)
    payload.setdefault("trial_index", int(trial_index))
    if not payload.get("trial_id"):
        payload["trial_id"] = f"trial_{int(trial_index):02d}"
    payload.setdefault("created_at", datetime.datetime.now().isoformat(timespec="seconds"))

    out_path = os.path.join(out_dir, f"trial_{int(trial_index):02d}.json")
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    log_info(f"Saved trial JSON: {out_path}")
    return out_path


def load_trial_json(json_path):
    """Load a trial file; ValueError (Japanese message) if it cannot be used."""
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"試行 JSON を読めません（{exc.lineno} 行目付近が不正）: {json_path}") from exc
    if isinstance(data, dict) and data.get("kind") == "composition":
        raise ValueError(f"層序モデルの記録（composition）です。試行 JSON ではありません: {json_path}")
    if not isinstance(data, dict) or "mode" not in data:
        raise ValueError(f"試行 JSON の形式が不正です: {json_path}")
    return normalize_trial_data(data)
