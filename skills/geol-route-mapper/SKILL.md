---
name: geol-route-mapper
description: Drives the GeolRouteMapper QGIS plugin from an AI agent through QGIS_code. Use when asked to build a survey basemap, import or edit strike and dip outcrops, model a geological boundary, or make a print layout with GeolRouteMapper in the user's running QGIS. Not for generic QGIS work or for editing the plugin code.
---

# GeolRouteMapper

## When to Use
- The user wants GeolRouteMapper operated in their open QGIS window.
- Not for other QGIS tasks (use the `qgis-live` skill of QGIS_code).

## Workflow

### Setup
Needed once:
1. QGIS 3.44 or later with the plugins **QGIS_code** and **GeolRouteMapper** enabled.
2. **Plugins > QGIS_code > Allow external control** turned on.
3. The client: `pipx install git+https://github.com/petrologyF/qgis_code`.

Check: `qgis-remote --list` shows one line per QGIS window. If it shows none, ask the user to check the two points above.

### Operate
1. **Protect the project.** Work on an empty project or a copy. Done: you know which project file is open and the user agrees to work in it.
2. **Get the API** and confirm it answers. Done: `ok` is `True`.

```python
from qgis.utils import plugins
api = plugins["geol_route_mapper"].api
print(api.describe()["ok"], sorted(api.describe()["operations"]))
```

3. **Run one operation per call** and print its result. Done: `ok` is `True` and you have read `warnings`.
4. **Show the result** with `qgis-remote --preview --preview-out map.png` and look at it. Done: the map shows what the step should add.
5. **Report** what changed and what comes next.

## Rules
- Every call starts with a fresh namespace: get `api` again each time.
- A result is a dict. On failure read `error_code`, `message` and `next_action`; do not retry blindly.
- One heavy operation per call. The default limit is 120 s; pass `--timeout` to the client for a longer wait, and tell the user that the window may stop responding while a model runs.
- Model operations write trial files beside the project (in `<project>_geol/`). Save the project copy somewhere disposable first.
- Never save over the user's project, delete layers or delete trials without asking.
- `generate_basemap` with `fetch_roads=True` sends the map area to a road service. Say so before running it.

## Edge Cases
- Geographic (longitude and latitude) DEM: the plugin reprojects it to the local UTM zone; check `get_state()` before modeling.
- `invalid_argument` on a model: an outcrop lacks strike or dip, or a target boundary has no outcrop. `next_action` says which.

## References
- [api.md](references/api.md): the order of operations, their main arguments and traps.
