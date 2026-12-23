# -*- coding: utf-8 -*-
"""Stratigraphy: the units, their order and how their contacts relate.

The outcrop table stays the only source of outcrops: its ``kind`` and ``label`` say which
unit or contact a row belongs to. This module only adds what the table cannot say, keyed by
the same label strings, so nothing is kept twice:

``{"units": [{"label": "A", "order": 0, "colour": None}, ...],
   "contacts": [{"label": "A/B", "relation": "conformable", "priority": 0,
                 "units": ["A", "B"]}, ...]}``

* ``order`` counts from the top: 0 is the youngest unit. Orders are renumbered 0, 1, 2, ...
* ``relation`` is ``conformable``, ``unconformable``, ``fault`` or ``none`` (a contact that
  is not confirmed or does not touch: no line is drawn for it).
* ``priority`` says which surface cuts the other: the larger number is cut last. It is 0
  for ``conformable`` and ``none`` and 1 to 99 for ``unconformable`` and ``fault``.
* A contact is not limited to neighbours: ``D/A`` is allowed, and so is a label without a
  slash, such as a fault ID ``F1`` (it then lists the units it separates, at most two).

Only one contact is drawn per run for now; the rest is kept for later models.
"""

import copy
import json
import re

from .boundary_rows import KIND_ATTITUDE, KIND_BOUNDARY, split_label

CONFORMABLE, UNCONFORMABLE, FAULT, NONE = "conformable", "unconformable", "fault", "none"
RELATIONS = (CONFORMABLE, UNCONFORMABLE, FAULT, NONE)
RELATION_TEXT = {CONFORMABLE: "整合", UNCONFORMABLE: "不整合", FAULT: "断層", NONE: "境界なし"}
CUTTING = (UNCONFORMABLE, FAULT)
MAX_PRIORITY = 99
VARIABLE = "grm_stratigraphy"
_COLOUR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_FROM_TEXT = {text: key for key, text in RELATION_TEXT.items()}


def empty():
    return {"units": [], "contacts": []}


def relation_key(value):
    """``"fault"`` for ``"fault"`` or ``"断層"``; ValueError for anything else."""
    text = str(value).strip()
    key = text if text in RELATIONS else _FROM_TEXT.get(text)
    if key is None:
        names = "、".join(f"{k}（{RELATION_TEXT[k]}）" for k in RELATIONS)
        raise ValueError(f"関係「{text}」は使えません。{names} のどれかにしてください。")
    return key


def _unit(label, order, colour=None):
    return {"label": label, "order": order, "colour": colour}


def _contact(label, units, relation=CONFORMABLE, priority=0):
    return {"label": label, "relation": relation, "priority": priority, "units": list(units)}


def triples_from_rows(rows):
    """``(kind, label, has_attitude)`` of trial rows ``[x, y, z, strike, dip, kind, label, ...]``."""
    triples = []
    for row in rows or []:
        if len(row) > 6 and row[6]:
            has = row[3] is not None and row[4] is not None
            triples.append((row[5], str(row[6]).strip(), has))
    return triples


def triples_from_params(params):
    """Triples of a trial's ``params``: its rows, then the chosen boundary and labels."""
    triples = triples_from_rows(params.get("outcrops"))
    target = params.get("target_boundary")
    if target:
        triples.append((KIND_BOUNDARY, str(target), False))
    for label in params.get("attitude_labels") or []:
        triples.append((KIND_ATTITUDE, str(label), False))
    return triples


def merge_labels(strat, triples):
    """A copy of ``strat`` that also has every unit and contact the triples mention.

    Existing entries are kept as they are. New units go to the end in label order; new
    contacts get the relation ``conformable``.
    """
    result = copy.deepcopy(strat or empty())
    units = {u["label"] for u in result["units"]}
    contacts = {c["label"] for c in result["contacts"]}
    new_units, new_contacts = set(), {}
    for kind, label, _ in triples:
        if not label:
            continue
        if kind == KIND_BOUNDARY:
            if label not in contacts:
                new_contacts[label] = split_label(label) or []
            new_units.update(new_contacts.get(label, []))
        elif label not in units and "/" not in label:
            new_units.add(label)
    for label in sorted(new_units - units):
        result["units"].append(_unit(label, len(result["units"])))
    known = {u["label"] for u in result["units"]}
    order = {u["label"]: u["order"] for u in result["units"]}
    for label, parts in sorted(new_contacts.items(), key=lambda item: (min((order[p] for p in item[1]), default=len(order)), item[0])):
        result["contacts"].append(_contact(label, [p for p in parts if p in known]))
    return result


def infer(triples):
    """The stratigraphy that the rows of a table or a trial imply (all relations conformable)."""
    return merge_labels(empty(), triples)


def from_params(params):
    return infer(triples_from_params(params or {}))


def normalise(strat):
    """A checked copy: orders renumbered, contact units filled in. ValueError (Japanese) if not usable."""
    if not isinstance(strat, dict):
        raise ValueError("層序は {units: [...], contacts: [...]} の形で渡してください。")
    units = _checked_units(strat.get("units") or [])
    labels = [u["label"] for u in units]
    contacts = _checked_contacts(strat.get("contacts") or [], labels)
    return {"units": units, "contacts": contacts}


def _checked_units(items):
    if not isinstance(items, list):
        raise ValueError("units は一覧（list）で渡してください。")
    seen, units = set(), []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not str(item.get("label", "")).strip():
            raise ValueError(f"層 {index + 1} 番目に名前（label）がありません。")
        label = str(item["label"]).strip()
        if "/" in label:
            raise ValueError(f"層の名前「{label}」に「/」は使えません。「/」は境界の名前（A/B）に使います。")
        if label in seen:
            raise ValueError(f"層「{label}」が重複しています。")
        seen.add(label)
        colour = item.get("colour")
        if colour is not None and not (isinstance(colour, str) and _COLOUR.match(colour)):
            raise ValueError(f"層「{label}」の色「{colour}」は #RRGGBB の形で書いてください。")
        order = item.get("order", index)
        if isinstance(order, bool) or not isinstance(order, int):
            raise ValueError(f"層「{label}」の順序は整数にしてください。")
        units.append((order, index, _unit(label, 0, colour)))
    ordered = [u for _, _, u in sorted(units, key=lambda t: (t[0], t[1]))]
    for number, unit in enumerate(ordered):
        unit["order"] = number
    return ordered


def _checked_contacts(items, unit_labels):
    if not isinstance(items, list):
        raise ValueError("contacts は一覧（list）で渡してください。")
    seen, contacts = set(), []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not str(item.get("label", "")).strip():
            raise ValueError(f"境界 {index + 1} 番目に名前（label）がありません。")
        label = str(item["label"]).strip()
        if label in seen:
            raise ValueError(f"境界「{label}」が重複しています。")
        seen.add(label)
        relation = relation_key(item.get("relation", CONFORMABLE))
        priority = _checked_priority(label, relation, item.get("priority", 0))
        units = _checked_contact_units(label, item.get("units"), unit_labels)
        contacts.append(_contact(label, units, relation, priority))
    return contacts


def _checked_priority(label, relation, value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"境界「{label}」の優先順位は整数にしてください。")
    if relation in CUTTING and not 1 <= value <= MAX_PRIORITY:
        raise ValueError(f"境界「{label}」（{RELATION_TEXT[relation]}）の優先順位は 1〜{MAX_PRIORITY} にしてください。")
    if relation not in CUTTING and value != 0:
        raise ValueError(f"境界「{label}」（{RELATION_TEXT[relation]}）の優先順位は 0 です。切断の順を決めるのは不整合と断層だけです。")
    return value


def _checked_contact_units(label, units, unit_labels):
    named = split_label(label)
    given = [str(u).strip() for u in units] if units is not None else None
    if named is not None:
        if given is not None and set(given) != set(named):
            raise ValueError(f"境界「{label}」の units {given} が名前の {named} と合いません。")
        given = named
    given = given or []
    if len(given) > 2 or len(set(given)) != len(given):
        raise ValueError(f"境界「{label}」の units は、重複しない 2 層までです。")
    unknown = [u for u in given if u not in unit_labels]
    if unknown:
        raise ValueError(f"境界「{label}」の層 {'、'.join(unknown)} が units にありません。先に層を登録してください。")
    return given


def move_unit(strat, label, step):
    """A copy with unit ``label`` moved ``step`` places down (positive) or up (negative); clamped."""
    result = copy.deepcopy(strat)
    units = result["units"]
    position = next((i for i, u in enumerate(units) if u["label"] == label), None)
    if position is None:
        raise KeyError(f"層「{label}」はありません。")
    target = max(0, min(len(units) - 1, position + step))
    units.insert(target, units.pop(position))
    for number, unit in enumerate(units):
        unit["order"] = number
    return result


def set_relation(strat, label, relation, priority=None):
    """A copy with the relation of contact ``label`` changed (and the priority kept in range)."""
    result = copy.deepcopy(strat)
    contact = next((c for c in result["contacts"] if c["label"] == label), None)
    if contact is None:
        raise KeyError(f"境界「{label}」はありません。")
    contact["relation"] = relation_key(relation)
    if contact["relation"] in CUTTING:
        contact["priority"] = max(1, int(priority if priority is not None else contact["priority"]))
    else:
        contact["priority"] = 0
    return result


def duplicate_priorities(strat):
    """Cutting contacts that share a ``priority``: ``[(priority, [labels])]`` by priority.

    Contacts that do not cut (``conformable``, ``none``) are never listed, whatever number they carry.
    """
    by_priority = {}
    for contact in strat["contacts"]:
        if contact["relation"] in CUTTING:
            by_priority.setdefault(contact["priority"], []).append(contact["label"])
    return [(value, labels) for value, labels in sorted(by_priority.items()) if len(labels) > 1]


def unit_colour(unit):
    """The unit's own colour, else the one the map marks use for that label."""
    if unit.get("colour"):
        return unit["colour"]
    from .outcrop_points import label_colour

    return label_colour(unit["label"], KIND_ATTITUDE)


def unit_colour_map(strat):
    """``{unit label: colour}`` of a stratigraphy (see ``unit_colour``)."""
    return {unit["label"]: unit_colour(unit) for unit in strat["units"]}


def count_outcrops(strat, triples):
    """Outcrops per unit and contact: ``{label: {"positions": n, "attitudes": n}}``.

    ``positions`` are rows with a place only; ``attitudes`` are rows that also have a
    strike and dip. A unit counts its attitude rows, a contact counts its boundary rows.
    """
    units = {u["label"]: {"positions": 0, "attitudes": 0} for u in strat["units"]}
    contacts = {c["label"]: {"positions": 0, "attitudes": 0} for c in strat["contacts"]}
    for kind, label, has in triples:
        table = contacts if kind == KIND_BOUNDARY else units
        if label in table:
            table[label]["attitudes" if has else "positions"] += 1
    return {"units": units, "contacts": contacts}


def same(first, second):
    """Do two stratigraphies say the same thing (after checking and renumbering)?"""
    try:
        return normalise(first) == normalise(second)
    except ValueError:
        return False


def to_text(strat):
    return json.dumps(strat, ensure_ascii=False, sort_keys=True)


def from_text(text):
    """The stratigraphy stored as text, or an empty one when the text is blank or unusable."""
    if not text:
        return empty()
    try:
        return normalise(json.loads(text))
    except (ValueError, TypeError):
        return empty()


def save_to_project(project, strat):
    """Keep the stratigraphy in the project variable ``grm_stratigraphy``."""
    from qgis.core import QgsExpressionContextUtils

    QgsExpressionContextUtils.setProjectVariable(project, VARIABLE, to_text(strat))


def load_from_project(project):
    from qgis.core import QgsExpressionContextUtils

    return from_text(QgsExpressionContextUtils.projectScope(project).variable(VARIABLE))
