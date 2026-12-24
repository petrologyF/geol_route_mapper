# -*- coding: utf-8 -*-
"""Python API for scripts and AI agents: every panel operation, without dialogs.

Rules every operation follows:

* It never opens a dialog (no file, message or input box). A choice that the panel
  asks for in a dialog is an argument here.
* It returns a JSON-serialisable ``dict``: ``{"ok": True, "warnings": [...], ...}``
  on success, ``{"ok": False, "error_code", "message", "next_action"}`` on failure.
* It goes through the same ``core/`` functions as the panel.

``describe()`` lists the operations with argument names, units and defaults.
"""

import functools
import math
import os

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsMapLayer,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)

from . import composition, layer_select, map_legend, print_layout, stratigraphy, trial_groups
from .layer_select import visible_layers
from .attitude_field import (
    DEFAULT_INTEGRATION,
    DEFAULT_SMOOTHNESS,
    INTEGRATIONS,
    SMOOTHNESS,
    check_integration,
    check_smoothness,
)
from .boundary_rows import (
    LABEL, TABLE_ROW, boundary_labels, default_attitude_labels, infer_kind, normalise_rows, target_rows,
)
from .coordinates import parse_latlon
from .outcrop_entry import build_entry, entry_cells
from .errors import ModelInputError
from .models import get_model
from .models.boundary import boundary_weight as _checked_boundary_weight
from .attitude import CONVENTION_JAPANESE, CONVENTION_RHR, CONVENTION_SIGNED, parse_attitude
from .basemap_generator import (
    LABEL_INDEX,
    LABEL_MAIN,
    LABEL_NONE,
    build_basemap,
)
from .dem import FILL_DISTANCE_DEFAULT, FILL_DISTANCE_MAX, add_below, check_dem, fill_nodata, nodata_value
from .exporter import export_layers_to_vector, export_to_mbtiles
from .geotrail_import import check_schema, import_geotrail_package, read_geotrail_outcrops
from .outcrop_points import DEFAULT_SYMBOL_MODE, SYMBOL_COLOUR_MODES, check_symbol_mode, restyle_marks
from .outcrop_import import (
    PointFile, guess_fields, locate_on_dem, read_outcrops, sample_dem, shift_to_table_basis,
)
from .persistence import outputs_dir
from .roads import credits_of, write_mbtiles_attribution
from .trials import default_trials_dir, load_trial_json
from .utils import log_error, working_crs

API_VERSION = 3
CONVENTIONS = (CONVENTION_RHR, CONVENTION_SIGNED, CONVENTION_JAPANESE)
LABEL_MODES = (LABEL_INDEX, LABEL_MAIN, LABEL_NONE)
ROAD_ERROR_MODES = ("skip", "error")


def _set_spins(*wanted):
    """Put ``(spin box, value, name)`` into the panel; None keeps what is there.

    The range of each box is the rule for the API too. Every value is checked
    before the first box changes, so a refused call leaves the panel as it was.
    """
    given = [(spin, float(value), name) for spin, value, name in wanted if value is not None]
    for spin, value, name in given:
        if not spin.minimum() <= value <= spin.maximum():
            raise ValueError(f"{name} は {spin.minimum():g} から {spin.maximum():g} の範囲です（指定: {value:g}）。")
    for spin, value, _ in given:
        spin.setValue(value)


class ApiError(Exception):
    """A failure with a code and the next action; the decorator turns it into a dict."""

    def __init__(self, error_code, message, next_action, **extra):
        super().__init__(message)
        self.payload = {
            "ok": False,
            "error_code": error_code,
            "message": message,
            "next_action": next_action,
            **extra,
        }


_NEXT_ACTION = {
    "not_found": "名前・ID・パスを確認してください。get_state() に、使えるレイヤと試行の一覧があります。",
    "invalid_argument": "describe() で引数の型・単位・範囲を確認し、値を直して再実行してください。",
    "failed": "message の原因を直して再実行してください。詳細は QGIS のログパネル（GeolRouteMapper）にあります。",
}


def _failure(code, message, next_action=None):
    return {
        "ok": False,
        "error_code": code,
        "message": message,
        "next_action": next_action or _NEXT_ACTION[code],
    }


def _operation(method):
    """Turn a result into ``{"ok": True, "warnings": [], ...}`` and any error into a dict."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            result = method(self, *args, **kwargs)
        except ApiError as exc:
            return exc.payload
        except ModelInputError as exc:
            return _failure("invalid_argument", exc.message, exc.next_action)
        except KeyError as exc:
            return _failure("not_found", str(exc.args[0]) if exc.args else "見つかりません。")
        except (ValueError, TypeError) as exc:
            return _failure("invalid_argument", str(exc))
        except Exception as exc:  # noqa: BLE001 - the caller gets a dict, not a traceback
            log_error(f"API {method.__name__} failed", exc)
            return _failure("failed", str(exc))
        return {"ok": True, "warnings": [], **result}

    return wrapper


def _arg(type_, default=None, description="", unit=None, allowed=None):
    spec = {"type": type_, "default": default, "description": description}
    if unit:
        spec["unit"] = unit
    if allowed is not None:
        spec["allowed"] = allowed
    return spec


_DEM = _arg("layer | id | name | None", None, "入力 DEM。None はパネルで選択中の DEM")
_EXTENT = _arg("[xmin, ymin, xmax, ymax] | None", None, "対象範囲。None は DEM 全体", unit="CRS の単位（通常 m）")
_CRS = _arg("str | None", None, "extent の座標系（例 EPSG:6676）。None は DEM の座標系")
_LAYERS_HELP = "照合順: レイヤ → ID → 名前（一意、大文字小文字は問わない）→ グループ名。"
_DECL = _arg("float | None", None, "磁気偏角（西偏が正）。補正済みのクリノメータなら 0", unit="deg", allowed="-90..90")

OPERATIONS = {
    "describe": {"summary": "この一覧を返す。", "args": {}},
    "get_state": {"summary": "パネルの入力、DEM、範囲、レイヤ、試行、未保存の有無を返す。", "args": {}},
    "check_dem": {
        "summary": "DEM を読めるか検査し、パス・座標系・大きさ・NoData の有無を返す。",
        "args": {"dem": _DEM},
        "errors": ["dem_unusable: 読めない、または未選択"],
    },
    "fill_nodata": {
        "summary": "DEM の空白（NoData）を補間した DEM を作り、プロジェクトに追加して選択する。",
        "args": {
            "dem": _DEM,
            "distance": _arg("int", FILL_DISTANCE_DEFAULT, "最大検索距離", unit="px", allowed=f"1..{FILL_DISTANCE_MAX}"),
        },
        "returns": "filled_dem（レイヤ情報）、changed。NoData 値のない DEM は changed=False",
    },
    "generate_basemap": {
        "summary": "等高線（計曲線・主曲線・補助曲線）、沢（任意）と道路の Basemap グループを（試行・取込グループの下、ユーザーのレイヤの上に）作る。",
        "args": {
            "dem": _DEM,
            "extent": _EXTENT,
            "crs": _CRS,
            "index_interval": _arg("float", 50.0, "計曲線の間隔", unit="m", allowed="5..1000、主曲線以上"),
            "contour_interval": _arg("float", 10.0, "主曲線の間隔", unit="m", allowed="1..500"),
            "aux_interval": _arg("float | 0 | None", None, "補助曲線の間隔。0 で作らない。None はパネルの値", unit="m", allowed="0.5..100、主曲線より小さい"),
            "label_mode": _arg("str | None", None, "標高ラベル", allowed=list(LABEL_MODES)),
            "fetch_roads": _arg("bool | None", None, "道路を取得する"),
            "road_source": _arg("str | None", None, "道路の取得元（失敗時はもう一方）", allowed=["gsi", "osm"]),
            "fallback_road_path": _arg("str | None", None, "取得に失敗したときに使う道路ファイル"),
            "on_road_error": _arg("str", "skip", "道路が得られないとき: 道路なしで続ける / 失敗にする", allowed=list(ROAD_ERROR_MODES)),
            "streams": _arg("bool | None", None, "沢を抽出する（パネルの初期値はオフ）"),
            "stream_threshold": _arg("float | None", None, "沢とする集水面積の下限", unit="ha", allowed="0.1..10000"),
            "stream_min_slope": _arg("float | None", None, "これより緩い所の沢を除く。0 で除かない", unit="deg", allowed="0..30"),
            "fill_nodata": _arg("bool", False, "生成の前に NoData を埋める"),
            "fill_distance": _arg("int | None", None, "NoData の最大検索距離", unit="px"),
            "extra_dems": _arg("[layer | id | name] | None", None, "入力 DEM につなげる DEM。None はパネルの「つなげる DEM」"),
        },
        "returns": "layers（id・name・crs・feature_count）、roads_missing、streams_missing、timing。extent=None は DEM 全体",
        "errors": ["invalid_argument: 間隔・モード", "road_unavailable: on_road_error='error' で道路なし"],
    },
    "list_outcrops": {"summary": "露頭テーブルの行を返す（x, y はモデル座標系）。", "args": {}, "returns": "outcrops（row・enabled・x・y・z・strike_deg・dip_deg・kind・label）、crs"},
    "add_outcrop": {
        "summary": "露頭を 1 点、表と露頭レイヤに追加する（地図クリック入力と同じ）。",
        "args": {
            "x": _arg("float", None, "X（crs の座標）"),
            "y": _arg("float", None, "Y（crs の座標）"),
            "crs": _arg("str | None", None, "x, y の座標系。None はモデル座標系（DEM のメートル座標系）"),
            "z": _arg("float | None", None, "標高。None は DEM から取る", unit="m"),
            "strike_deg": _arg("float | None", None, "走向（右手則・測定値）。dip_deg と対で渡す", unit="度"),
            "dip_deg": _arg("float | None", None, "傾斜", unit="度"),
            "kind": _arg("str | None", None, "boundary / attitude。None は区分の / の有無で決める"),
            "label": _arg("str", "", "区分（境界は A/B、姿勢は A）"),
        },
        "returns": "row（1 始まり）、outcrop",
    },
    "update_outcrop": {
        "summary": "表の 1 行を直す。渡した値だけが変わる。位置を動かして z を省くと DEM から取り直す。",
        "args": {
            "row": _arg("int", None, "list_outcrops の row"),
            "x": _arg("float | None", None, "X。y と対で渡す"),
            "y": _arg("float | None", None, "Y"),
            "crs": _arg("str | None", None, "x, y の座標系"),
            "z": _arg("float | None", None, "標高", unit="m"),
            "strike_deg": _arg("float | None", None, "走向", unit="度"),
            "dip_deg": _arg("float | None", None, "傾斜", unit="度"),
            "kind": _arg("str | None", None, "boundary / attitude"),
            "label": _arg("str | None", None, "区分"),
            "enabled": _arg("bool | None", None, "計算に使うか"),
        },
        "returns": "row、outcrop",
    },
    "delete_outcrop": {
        "summary": "表の 1 行を消す。後ろの行の番号は 1 つ繰り上がる。",
        "args": {"row": _arg("int", None, "list_outcrops の row")},
        "returns": "remaining（残りの露頭の数）",
    },
    "import_outcrops": {
        "summary": "点レイヤまたは点ファイル（CSV / GPKG / GeoJSON / SHP）から露頭（x, y, z, 走向, 傾斜）を読み、露頭テーブルに入れる。layer（読込済みレイヤ）か path（ファイル）のどちらか一方だけを渡す。",
        "args": {
            "layer": _arg("layer | id | name | None", None, "読込済みの点レイヤ（オブジェクト・ID・名前）。ファイルのパスは受け付けない（path= を使う）。path と同時には渡せない"),
            "path": _arg("str | None", None, "点ファイルのパス。layer と同時には渡せない。CSV は UTF-8（BOM 可）か Shift_JIS を自動判別"),
            "crs": _arg("str | None", None, "path の CSV の座標系（例 EPSG:6676）。None は DEM の座標系。GPKG などは自身の座標系"),
            "x_field": _arg("str | None", None, "CSV の X（経度）の列。None は列名から推測"),
            "y_field": _arg("str | None", None, "CSV の Y（緯度）の列。None は列名から推測"),
            "dem": _DEM,
            "strike_field": _arg("str | None", None, "走向の列。None は列名から推測"),
            "dip_field": _arg("str | None", None, "傾斜の列"),
            "attitude_field": _arg("str | None", None, "「N30E 50W」形式の 1 列"),
            "kind_field": _arg("str | None", None, "種別（boundary / attitude、境界 / 姿勢）の列。None は列名から推測"),
            "label_field": _arg("str | None", None, "区分（境界は A/B、姿勢は A）の列。種別が空なら / の有無で推定"),
            "elevation_field": _arg("str | None", None, "標高の列。空なら DEM から取る"),
            "convention": _arg("str", CONVENTION_RHR, "走向・傾斜の表記", allowed=list(CONVENTIONS)),
            "fill_table": _arg("bool", True, "Tab 2 の露頭テーブルに入れる"),
        },
        "returns": "outcrops（[x, y, z, strike_deg, dip_deg]、区分の列があれば末尾に kind と label。モデル座標系 m）、imported、skipped_count、skipped（理由）、crs。境界の走向・傾斜は空でよい",
    },
    "import_geotrail": {
        "summary": "GeoTrail の ZIP・フォルダ・読込済みレイヤから露頭を読む。真北基準の走向は、設定中の磁気偏角を足した測定値の基準に換算して表に入れる（偏角は変えない）。",
        "args": {
            "source": _arg("path | layer | id | name", None, "GeoTrail の ZIP かフォルダ、または structures レイヤ"),
            "dem": _DEM,
            "fill_table": _arg("bool", True, "Tab 2 の露頭テーブルに入れる"),
        },
        "returns": "import_outcrops と同じ。overturned（逆転層の数）",
    },
    "run_planar_model": {
        "summary": "平面モデル。1 露頭の走向・傾斜から地層等高線と境界線を作る。x0/y0/z0/strike_deg/dip_deg を省くと、露頭テーブルの基準露頭（走向・傾斜のある行。種別は境界でも姿勢でもよい）を使う。",
        "args": {
            "dem": _DEM,
            "model_name": _arg("str | None", None, "試行の名前"),
            "x0": _arg("float | None", None, "基準露頭の東距", unit="m"),
            "y0": _arg("float | None", None, "基準露頭の北距", unit="m"),
            "lat": _arg("float | None", None, "x0/y0 の代わりの緯度", unit="deg"),
            "lon": _arg("float | None", None, "x0/y0 の代わりの経度", unit="deg"),
            "z0": _arg("float | None", None, "基準露頭の標高", unit="m"),
            "strike_deg": _arg("float | None", None, "走向（右手則）", unit="deg", allowed="0..360"),
            "dip_deg": _arg("float | None", None, "傾斜", unit="deg", allowed="0 以上 90 未満"),
            "contour_interval": _arg("float | None", None, "地層等高線の間隔", unit="m"),
            "declination_west_deg": _DECL,
            "save_json": _arg("bool", True, "trial_NN.json を保存する"),
        },
        "returns": "group_name、json_path、misfit_m（max_abs と露頭ごと。per_outcrop は label=地図の番号、no、row=表の行番号［境界モデルのみ］、unit_label=区分名［A/B など］、misfit_m）、executed_by='api'",
        "errors": ["invalid_argument: 垂直層（傾斜 90° 以上）、範囲外の走向"],
    },
    "run_boundary_model": {
        "summary": "境界＋周囲姿勢モデル。対象境界の露頭を通り、参考にする姿勢の平均（法線の距離重み平均）に沿って境界面を引く。",
        "args": {
            "dem": _DEM,
            "outcrops": _arg("[[x, y, z, strike|null, dip|null, kind, label], ...] | None", None, "露頭の行。None は Tab 2 の表。kind は boundary / attitude（空なら label から推定）", unit="m, deg"),
            "target_boundary": _arg("str | None", None, "対象境界（例 A/B）。None は境界が 1 種類のときだけ自動"),
            "attitude_labels": _arg("[str] | None", None, "参考にする姿勢の区分。None は対象の両隣（A/B なら A と B、境界自身に姿勢があればそれも）"),
            "smoothness": _arg("str", DEFAULT_SMOOTHNESS, "露頭への敏感さ。local（近くの露頭に敏感）/ standard / smooth（広域の曲がりだけ）/ almost_planar（参考姿勢の平均で 1 枚の平面）", allowed=list(SMOOTHNESS)),
            "integration": _arg("str", DEFAULT_INTEGRATION, "面の作り方。line（各境界点からの直線積分）/ poisson（格子全体の最小二乗。ほぼ平面でノイズがあるときに滑らかな面になりやすい。緩い褶曲の合成テストでは line より誤差が大きかった。既定は line）", allowed=list(INTEGRATIONS)),
            "boundary_weight": _arg("float", 2.0, "走向・傾斜を持つ対象境界の行の事前重み（層内の姿勢は 1）。0 より大きい有限の数", allowed="> 0"),
            "suppress_outliers": _arg("bool", True, "周囲から大きくずれた姿勢の重みを Huber 法で下げる（消さない）。参考姿勢 3 点以下では下げない"),
            "model_name": _arg("str | None", None, "試行の名前"),
            "contour_interval": _arg("float | None", None, "地層等高線の間隔", unit="m"),
            "declination_west_deg": _DECL,
            "save_json": _arg("bool", True, "trial_NN.json を保存する"),
        },
        "returns": "run_planar_model と同じ。さらに outlier_checks（items: no=表の行番号, label, theta_loo_deg=一つ抜きの角度差 deg, theta_axis_deg=面としての角度差, weight, flag=outlier/direction/null。sigma_deg, k_deg, flag_deg, damped）、side_check（units の above/below、upper、reversed、judged と reason）、warnings。misfit_m は対象境界の各点",
        "errors": ["invalid_argument: 姿勢の行に走向・傾斜がない、対象境界がない、参考姿勢が 0 件、姿勢が打ち消し合う（next_action を参照）"],
    },
    "run_curved_model": {
        "summary": "旧モデル（傾斜制約）。新しい解析は run_boundary_model を使う。全露頭に走向・傾斜が必要。",
        "args": {
            "dem": _DEM,
            "model_name": _arg("str | None", None, "試行の名前"),
            "control_points": _arg("[[x, y, z], ...] | None", None, "点。None は露頭から作る", unit="m"),
            "outcrop_attitudes": _arg("[[x, y, z, strike, dip], ...] | None", None, "露頭。None はテーブルから", unit="m, deg"),
            "contour_interval": _arg("float | None", None, "地層等高線の間隔", unit="m"),
            "declination_west_deg": _DECL,
            "save_json": _arg("bool", True, "trial_NN.json を保存する"),
        },
        "returns": "run_planar_model と同じ",
    },
    "plan_stratigraphy_model": {
        "summary": "層序の全境界を一括作図する前の事前見積（何も作らない・ダイアログなし）。露頭テーブルと層序（Tab 2）を使う。逆転と切断の検出のため、境界ごとに面を試し当てはめる。",
        "args": {
            "dem": _DEM,
            "smoothness": _arg("str", "standard", "露頭への敏感さ", allowed=list(SMOOTHNESS)),
            "integration": _arg("str", DEFAULT_INTEGRATION, "面の作り方", allowed=list(INTEGRATIONS)),
            "declination_west_deg": _DECL,
        },
        "returns": "runnable（実行できるか）、errors、warnings、contacts（label, relation, priority, units, boundary_points, attitudes, own_attitudes, status=run/skipped/excluded/no_data/error）、cuts（target, by, side=below/above）、splits（fault, target）、faults、skipped、excluded（逆転の疑いで除く境界）、side_checks",
        "errors": ["errors が空でなければ run_stratigraphy_model は実行されない（priority の重複、不整合が 2 層を分けない、不整合を境界がまたぐ、不整合・断層の姿勢が 0 件など）"],
    },
    "run_stratigraphy_model": {
        "summary": "層序の全境界を一括で作図する。境界ごとに面を当てはめ、不整合と断層で切り、Composite_NN グループに境界線・地層等高線・断層線（Fault_<ID>）を入れる。composition_NN.json を保存する（試行 JSON は v4 のまま）。",
        "args": {
            "dem": _DEM,
            "smoothness": _arg("str", "standard", "露頭への敏感さ", allowed=list(SMOOTHNESS)),
            "integration": _arg("str", DEFAULT_INTEGRATION, "面の作り方", allowed=list(INTEGRATIONS)),
            "contour_interval": _arg("float | None", None, "地層等高線の間隔。None は Tab 2 の値", unit="m"),
            "declination_west_deg": _DECL,
            "save_json": _arg("bool", True, "composition_NN.json を保存する"),
            "polygons": _arg("bool", True, "地表の地層ポリゴン（Geology_Polygons_*）を作り、境界線を地質図の線種にする"),
        },
        "returns": "group_name（Composite_NN）、composition_path（json_path も同じ値）、layers（作ったレイヤ名）、contacts（label, relation, blocks, eroded_share=切断された面積の割合, band_share=断層帯の割合, outside_hull_share=露頭の外側（外挿）の割合, valid_pixels）、units（層ごとの share と area_m2、新しい順）、warnings、executed_by='api'",
        "errors": ["invalid_stratigraphy: plan の errors をそのまま返す（errors 配列）。何も作らない"],
    },
    "reload_composition": {
        "summary": "保存した composition_NN.json から、層序・露頭・設定のとおりに Composite_NN グループを描き直す（新しい番号のグループ。composition JSON は増やさない）。露頭表と層序パネルは変えない。試行 JSON は reload_trial。",
        "args": {
            "json_path": _arg("str | None", None, "composition_NN.json のパス。None なら composition_number を使う"),
            "composition_number": _arg("int | None", None, "NN。試行フォルダの composition_NN.json を読む"),
            "dem": _arg("layer | id | name | None", None, "描く DEM。None は記録と同じ名前のレイヤ、なければ Tab 1 の DEM"),
        },
        "returns": "run_stratigraphy_model と同じ（group_name、layers、contacts、warnings、executed_by='api'）。source_group=もとの Composite_NN。DEM の座標系・大きさや切断が記録と違うときは warnings に書く",
        "errors": ["not_found: JSON がない", "invalid_argument: JSON が壊れている・composition でない・スキーマ違い・必要な項目なし、層序が今の版で受け付けられない、引数の指定が足りない", "invalid_stratigraphy: 描き直しの計画にエラーがある"],
    },
    "list_trials": {"summary": "試行（Trial_NN_*）の一覧、表示中の試行、概要を返す。", "args": {}},
    "select_trial": {
        "summary": "試行を表示する。overlay=False は選んだ試行だけ、True は今の表示に重ねる。",
        "args": {
            "trial_name": _arg("str", None, "Trial_NN_<model>"),
            "overlay": _arg("bool", False, "重ねて表示する"),
        },
    },
    "reload_trial": {
        "summary": "保存済みの trial_NN.json を読み、同じ試行を再描画する（v1〜v3 も読める。層序は推定して補う）。",
        "args": {
            "json_path": _arg("str | None", None, "JSON のパス"),
            "trial_number": _arg("int | None", None, "json_path の代わりに試行の番号（保存フォルダから探す）"),
            "dem": _DEM,
            "stratigraphy_policy": _arg(
                "str", "keep",
                "読み込んだ試行の層序が現在の層序と違うときの扱い。keep は現在の層序を保つ（足りない層・境界だけ補う）、replace は読み込んだ層序に置き換える。ダイアログは出さない",
                allowed=["keep", "replace"],
            ),
        },
        "errors": ["invalid_argument: stratigraphy_policy が keep / replace 以外、または層序が不正"],
    },
    "get_stratigraphy": {
        "summary": "層（上が新しい順）と境界（関係・切断順・構成する層）、それぞれの露頭数（位置のみ / 姿勢あり）と試行の有無を返す。露頭は表が正本で、ここは層序の付加情報だけ。",
        "args": {},
    },
    "set_symbol_style": {
        "summary": "走向・傾斜記号の配色を切り替える。プロジェクトに保存し、表示中の露頭の印、このプラグインが色付けした露頭レイヤ（style_input_layer のレイヤと Attitudes_*）、以後の作図に使う。傾斜角の数値は 0°<傾斜<90° の点に出る。",
        "args": {
            "mode": _arg("str", DEFAULT_SYMBOL_MODE, "black_dot（黒の記号＋中心点だけ地層色。塗色した地質図向け）/ unit（記号全体が地層色）/ black（全部黒。印刷向け）", allowed=list(SYMBOL_COLOUR_MODES)),
            "layers": _arg("[layer | id | name] | None", None, "塗り直すレイヤ。None は色付け済みの全レイヤ"),
        },
        "returns": "mode、layers（塗り直したレイヤ名）",
        "errors": ["invalid_argument: mode が候補にない"],
    },
    "set_stratigraphy": {
        "summary": "層序を置き換えて保存する。表にある区分で足りないものは、自動で補う。関係と切断順は run_stratigraphy_model が使う（境界ごとの作図は切断しない）。",
        "args": {
            "units": _arg("list[dict]", None, "[{label: 'A', order: 0, colour: '#RRGGBB' | None}]。order は上が 0（新しい）。label に「/」は使えない"),
            "contacts": _arg(
                "list[dict]", None,
                "[{label: 'A/B' または断層 ID, relation: conformable|unconformable|fault|none（整合/不整合/断層/境界なし も可）, priority: 整数, units: [層, 層]}]。"
                "priority は整合・境界なしで 0、不整合・断層で 1〜99（大きいほど後から切る）。隣り合わない D/A も可。「境界なし」は未確認または接していない境界で、線を引かない",
            ),
        },
        "returns": "get_stratigraphy と同じ。duplicate_priorities（[{priority, contacts}]）と、その内容の warnings",
        "errors": ["invalid_argument: 重複、未登録の層、関係・優先順位・色の不正"],
    },
    "delete_trial": {"summary": "試行のグループを地図から外す（JSON は残る）。", "args": {"trial_name": _arg("str", None, "Trial_NN_<model>")}},
    "export_vector": {
        "summary": "レイヤを EPSG:4326 の GeoJSON か FlatGeobuf に書く。",
        "args": {
            "output_dir": _arg("str", None, "出力フォルダ"),
            "layers": _arg("[layer | id | name | group name]", None, _LAYERS_HELP + " グループ名はその中のベクタすべて。ラスタは対象外（warnings に件数）"),
            "driver": _arg("str", "GeoJSON", "形式", allowed=["GeoJSON", "FlatGeobuf"]),
        },
        "returns": "paths",
    },
    "export_mbtiles": {
        "summary": "レイヤを MBTiles に書く。layers を省略すると表示中のレイヤ。",
        "args": {
            "output_path": _arg("str", None, ".mbtiles のパス"),
            "dem": _DEM,
            "extent": _EXTENT,
            "crs": _CRS,
            "min_zoom": _arg("int | None", None, "最小ズーム", allowed="0..22"),
            "max_zoom": _arg("int | None", None, "最大ズーム", allowed="0..22"),
            "layers": _arg("[layer | id | name | group name] | None", None, _LAYERS_HELP + " None は表示中のレイヤ、[] はエラー。実行中だけ可視状態を変え、終わると戻す"),
        },
        "returns": "path",
    },
    "plan_print_layout": {
        "summary": "印刷レイアウトの枚数を見積もる（何も作らない）。",
        "args": {
            "paper": _arg("str", "A4", "用紙（B4 は JIS 257×364 mm）", allowed=list(print_layout.PAPERS)),
            "landscape": _arg("bool", False, "横向き"),
            "scale": _arg("int", 5000, "縮尺の分母", allowed="例 2500, 5000, 10000"),
            "dem": _DEM,
            "extent": _EXTENT,
            "crs": _CRS,
            "overlap_ratio": _arg("float", print_layout.OVERLAP_RATIO, "隣のページと重ねる割合（地図枠の幅・高さに対する比）", allowed="0.0..0.25"),
            "title": _arg("str | None", None, "図のタイトル。指定すると地図の右に欄を取る"),
            "subtitle": _arg("str | None", None, "サブタイトル。指定すると地図の右に欄を取る"),
            "legend": _arg("bool | None", None, "地質凡例の欄。None は地層ポリゴンを描くときだけ"),
            "layers": _arg("list | None", None, "create_print_layout に渡すのと同じレイヤ。None は地図に表示中のレイヤ"),
        },
        "returns": "rows、cols、pages、needs_confirmation、text、overlap_ratio",
        "errors": ["invalid_argument: overlap_ratio が 0.0..0.25 の外"],
    },
    "create_print_layout": {
        "summary": "複数ページの印刷レイアウトを 1 つ作り、レイアウトマネージャに登録する。",
        "args": {
            "paper": _arg("str", "A4", "用紙", allowed=list(print_layout.PAPERS)),
            "landscape": _arg("bool", False, "横向き"),
            "scale": _arg("int", 5000, "縮尺の分母"),
            "dem": _DEM,
            "extent": _EXTENT,
            "crs": _CRS,
            "overlap_ratio": _arg("float", print_layout.OVERLAP_RATIO, "隣のページと重ねる割合（地図枠の幅・高さに対する比）", allowed="0.0..0.25"),
            "name": _arg("str | None", None, "レイアウト名。None は Print_<用紙>_<P|L>_<縮尺>（例 Print_A4_P_5000）。同名があれば _02, _03 を付ける"),
            "declination_west_deg": _arg("float | None", None, "北マークの磁気偏角（西偏が正）。None は Tab 2 の現在値", unit="deg", allowed="-90..90"),
            "allow_large": _arg("bool", False, f"{print_layout.CONFIRM_ABOVE} 枚を超えても作る"),
            "open_designer": _arg("bool", False, "レイアウトデザイナを開く"),
            "title": _arg("str | None", None, "図のタイトル。指定すると地図の右に欄を取る"),
            "subtitle": _arg("str | None", None, "サブタイトル"),
            "legend": _arg("bool | None", None, "地質凡例の欄（地層は新しい順）。None は地層ポリゴンを描くときだけ"),
            "fine_contours": _arg("bool", True, "ベースマップの補助（1 m）等高線を印刷に含める。画面の表示は変えない"),
            "layers": _arg("[layer | id | name | group name] | None", None, _LAYERS_HELP + " None は表示中のレイヤ、[] はエラー。指定すると地図アイテムに固定（前面から背面はレイヤツリーの順）"),
        },
        "errors": [f"too_many_pages: {print_layout.CONFIRM_ABOVE} 枚超。planned に見積もりを返し、何も作らない"],
    },
    "show_dock": {"summary": "ドックを表示する。", "args": {}},
    "hide_dock": {"summary": "ドックを隠す。", "args": {}},
    "set_tab": {"summary": "タブを切り替える（0 ベースマップ、1 地層モデル、2 出力）。", "args": {"index": _arg("int", None, "タブ番号", allowed="0..2")}},
    "set_dem": {"summary": "入力 DEM を選ぶ。", "args": {"dem": _DEM}},
}


def _layer_info(layer):
    """Id, name, CRS, kind and feature count of ``layer`` (all JSON types)."""
    info = {"id": layer.id(), "name": layer.name(), "crs": layer.crs().authid()}
    if isinstance(layer, QgsVectorLayer):
        info.update(type="vector", feature_count=int(layer.featureCount()))
    elif isinstance(layer, QgsRasterLayer):
        info.update(type="raster")
    return info


def _plain(value):
    """A JSON value: numbers as float, text and None unchanged."""
    return value if value is None or isinstance(value, str) else float(value)


def _rect_list(rect):
    return [rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()]


class GeolRouteMapperAPI:
    """Facade over GeolRouteMapperPlugin and its dock. See the module docstring."""

    def __init__(self, plugin):
        self._plugin = plugin

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _dock(self):
        dock = getattr(self._plugin, "dock_widget", None)
        if dock is None:
            raise ApiError(
                "dock_unavailable",
                "GeolRouteMapper のドックが初期化されていません。",
                "プラグインを有効にし、show_dock() を呼んでから再実行してください。",
            )
        return dock

    @staticmethod
    def _find_layer(item, kind=QgsMapLayer):
        """A layer from an object, an ID or a unique (case-insensitive) name."""
        if isinstance(item, QgsMapLayer):
            return item
        project = QgsProject.instance()
        layer = project.mapLayer(str(item))
        if layer is None:
            matches = project.mapLayersByName(str(item))
            if not matches:
                lowered = str(item).casefold()
                matches = [l for l in project.mapLayers().values() if l.name().casefold() == lowered]
            if len(matches) > 1:
                raise ValueError(f"レイヤ名「{item}」が複数あります。レイヤ ID で指定してください。")
            layer = matches[0] if matches else None
        if not isinstance(layer, kind):
            raise KeyError(f"レイヤ「{item}」が見つかりません。")
        return layer

    def _resolve_dem(self, dem=None):
        dock = self._dock()
        if dem is None:
            current = dock.dem_combo.currentLayer()
            if current is None:
                raise ValueError("DEM が選択されていません。dem=<レイヤ・ID・名前> を渡してください。")
            return current
        layer = self._find_layer(dem, QgsRasterLayer)
        dock.dem_combo.setLayer(layer)
        return layer

    @staticmethod
    def _to_extent(extent, crs, default_crs):
        """``(QgsRectangle, authid)`` from ``[xmin, ymin, xmax, ymax]``, or None."""
        if extent is None:
            return None
        if isinstance(extent, QgsRectangle):
            rect = extent
        elif len(extent) == 4:
            rect = QgsRectangle(*(float(v) for v in extent))
        else:
            raise ValueError("extent は [xmin, ymin, xmax, ymax] で指定してください。")
        return rect, crs or default_crs

    @staticmethod
    def _dem_info(layer):
        info = {**_layer_info(layer), "path": layer.source()}
        info.update(width=layer.width(), height=layer.height(), pixel_size=layer.rasterUnitsPerPixelX())
        try:
            value = nodata_value(layer)
        except ValueError:
            value = None
        info.update(has_nodata=value is not None, nodata_value=value)
        return info

    # ------------------------------------------------------------------
    # Information
    # ------------------------------------------------------------------
    @_operation
    def describe(self):
        """Operations with their arguments, units, defaults and errors."""
        return {
            "api_version": API_VERSION,
            "conventions": {
                "return": "dict。成功 {ok: True, warnings: [...], ...}、失敗 {ok: False, error_code, message, next_action}",
                "dialogs": "ダイアログは開かない。選択は引数で渡す。",
                "units": "距離は m、角度は deg、画素は px",
            },
            "operations": OPERATIONS,
        }

    @_operation
    def get_state(self):
        """Panel inputs, the DEM, the range, layers, trials and whether the project is saved."""
        dock = self._dock()
        layer = dock.dem_combo.currentLayer()
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        extent = dock.bm_range.extent
        layers = []
        for item in project.mapLayers().values():
            node = root.findLayer(item.id())
            layers.append({**_layer_info(item), "visible": bool(node and node.isVisible())})
        return {
            "tab": dock.tabs.tabText(dock.tabs.currentIndex()),
            "dock_visible": bool(dock.isVisible()),
            "dem": None if layer is None else self._dem_info(layer),
            "dem_layers": [_layer_info(l) for l in project.mapLayers().values() if dock._is_dem(l)],
            "extent": None if extent is None else {"bbox": _rect_list(extent[0]), "crs": extent[1]},
            "declination_west_deg": dock.st_declination.value(),
            "layers": layers,
            "boundary_choice": {
                "targets": [dock.bd_target.itemText(i) for i in range(dock.bd_target.count())],
                "target": dock.bd_target.currentText(),
                "attitude_labels": dock._selected_reference_labels(),
                "smoothness": dock.bd_smoothness.currentData(),
                "suppress_outliers": dock.bd_suppress.isChecked(),
                "integration": dock.bd_integration.currentData(),
            },
            "active_trial": dock._active_trial,
            "trials": [g.name() for g in trial_groups.list_trials(root)],
            "stratigraphy": dock.stratigraphy_report(),
            "composition": {
                "groups": [g.name() for g in trial_groups.list_composites(root)],
                "last": dock._last_composition,
            },
            "project_saved": bool(project.fileName()),
            "project_path": project.fileName(),
        }

    @_operation
    def check_dem(self, dem=None):
        """Whether the DEM can be used, with its path, CRS, size and NoData."""
        layer = self._resolve_dem(dem)
        try:
            check_dem(layer)
        except ValueError as exc:
            raise ApiError("dem_unusable", str(exc), "別の DEM を選ぶか、ファイルの場所を確認してください。")
        return {"usable": True, "dem": self._dem_info(layer)}

    # ------------------------------------------------------------------
    # Dock
    # ------------------------------------------------------------------
    @_operation
    def show_dock(self):
        dock = self._dock()
        dock.show()
        dock.raise_()
        return {"visible": True}

    @_operation
    def hide_dock(self):
        self._dock().hide()
        return {"visible": False}

    @_operation
    def set_tab(self, index):
        dock = self._dock()
        index = int(index)
        if not 0 <= index < dock.tabs.count():
            raise ValueError(f"タブ番号 {index} は範囲外です（0..{dock.tabs.count() - 1}）。")
        dock.tabs.setCurrentIndex(index)
        return {"tab": dock.tabs.tabText(index)}

    @_operation
    def set_dem(self, dem):
        return {"dem": _layer_info(self._resolve_dem(dem))}

    # ------------------------------------------------------------------
    # DEM and basemap
    # ------------------------------------------------------------------
    @_operation
    def fill_nodata(self, dem=None, distance=FILL_DISTANCE_DEFAULT):
        dock = self._dock()
        layer = self._resolve_dem(dem)
        filled = fill_nodata(
            layer, distance, output_dir=outputs_dir(default_trials_dir()), iface=dock.iface
        )
        if filled is layer:
            return {
                "changed": False,
                "filled_dem": _layer_info(layer),
                "warnings": ["この DEM には NoData 値がないため、変更していません。"],
            }
        add_below(QgsProject.instance(), filled, layer, visible=False)
        dock.dem_combo.setLayer(filled)
        return {"changed": True, "filled_dem": {**_layer_info(filled), "path": filled.source()}}

    @_operation
    def generate_basemap(
        self,
        dem=None,
        extent=None,
        crs=None,
        index_interval=None,
        contour_interval=None,
        aux_interval=None,
        label_mode=None,
        fetch_roads=None,
        road_source=None,
        fallback_road_path=None,
        on_road_error="skip",
        fill_nodata=False,
        fill_distance=None,
        extra_dems=None,
        streams=None,
        stream_threshold=None,
        stream_min_slope=None,
    ):
        dock = self._dock()
        if on_road_error not in ROAD_ERROR_MODES:
            raise ValueError(f"on_road_error は {ROAD_ERROR_MODES} のどちらかです。")
        if label_mode is not None and label_mode not in LABEL_MODES:
            raise ValueError(f"label_mode は {LABEL_MODES} のどれかです。")
        if road_source is not None and road_source not in ("gsi", "osm"):
            raise ValueError("road_source は 'gsi' か 'osm' です。")
        layer = self._resolve_dem(dem)

        # The panel keeps the same values, so a later click on the button repeats this run.
        _set_spins(
            (dock.bm_index_interval, index_interval, "index_interval"),
            (dock.bm_contour_interval, contour_interval, "contour_interval"),
            (dock.bm_aux_interval, aux_interval or None, "aux_interval"),  # 0 switches the lines off
            (dock.bm_stream_threshold, stream_threshold, "stream_threshold"),
            (dock.bm_stream_min_slope, stream_min_slope, "stream_min_slope"),
        )
        if streams is not None:
            dock.bm_extract_streams.setChecked(bool(streams))
        if aux_interval is not None:
            dock.bm_aux_enabled.setChecked(bool(aux_interval))
        if label_mode is not None:
            dock.bm_label_mode.setCurrentIndex(dock.bm_label_mode.findData(label_mode))
        if fetch_roads is not None:
            dock.bm_fetch_roads.setChecked(bool(fetch_roads))
        if road_source is not None:
            dock.bm_road_source.setCurrentIndex(dock.bm_road_source.findData(road_source))
        target = self._to_extent(extent, crs, layer.crs().authid())
        dock.bm_range.set_extent(target)

        def road_picker():
            if fallback_road_path:
                return fallback_road_path
            if on_road_error == "error":
                raise ApiError(
                    "road_unavailable",
                    "道路を取得できませんでした。",
                    "fallback_road_path に道路ファイルを渡すか、on_road_error='skip' で道路なしにしてください。",
                )
            return ""

        joined = [self._find_layer(item, QgsRasterLayer) for item in extra_dems or []]
        run = build_basemap(
            layer,
            dock._basemap_options(),
            fill_distance=(fill_distance or FILL_DISTANCE_DEFAULT) if fill_nodata else None,
            extent=target,
            road_picker=road_picker,
            iface=dock.iface,
            folder=outputs_dir(default_trials_dir()),
            extra_dems=joined or dock._extra_dems(),
        )
        dock._add_basemap_dems(run)
        group = QgsProject.instance().layerTreeRoot().findGroup("Basemap")
        layers = [_layer_info(n.layer()) for n in group.findLayers() if n.layer()] if group else []
        warnings = []
        if run.result.roads_missing:
            warnings.append("道路を取得できなかったため、道路なしで生成しました。")
        if run.result.streams_missing:
            warnings.append("沢が見つかりませんでした。stream_threshold か stream_min_slope を下げてください。")
        return {
            "dem": _layer_info(run.dem),
            "layers": layers,
            "roads_missing": run.result.roads_missing,
            "streams_missing": run.result.streams_missing,
            "timing": run.result.timing,
            "warnings": warnings,
        }

    # ------------------------------------------------------------------
    # Outcrops
    # ------------------------------------------------------------------
    @staticmethod
    def _outcrop_result(outcrops, skipped, target_crs, **extra):
        return {
            "outcrops": [[_plain(v) for v in row] for row in outcrops],
            "imported": len(outcrops),
            "skipped_count": len(skipped),
            "skipped": list(skipped),
            "crs": target_crs.authid(),
            **extra,
        }

    def _outcrop_record(self, dock, row):
        """Row ``row`` (0 based) as JSON values, or None for an empty or half-typed row."""
        texts = [dock._cell(row, c) for c in range(8)]
        first, second, z, strike, dip, _, kind, label = texts
        if not (first and second):
            return None
        try:
            if dock._coord_mode == "latlon":
                x, y = dock._latlon_to_xy(*parse_latlon(first, second), dock._require_model_crs())
            else:
                x, y = float(first), float(second)
            attitude = parse_attitude(strike, dip) if strike and dip else (None, None)
            kind = infer_kind(kind, label)
            z = float(z) if z else None
        except ValueError:
            return None
        return {
            "row": row + 1, "enabled": dock._row_enabled(row), "x": x, "y": y, "z": z,
            "strike_deg": attitude[0], "dip_deg": attitude[1], "kind": kind, "label": label,
        }

    @staticmethod
    def _table_row(dock, row):
        if isinstance(row, bool) or not isinstance(row, int) or not 1 <= row <= dock.cv_table.rowCount():
            raise ValueError(f"row は 1 から {dock.cv_table.rowCount()} の整数です。")
        return row - 1

    def _position(self, dock, x, y, crs, z):
        """Cell texts of the position, and the elevation (from the DEM when not given)."""
        if not all(math.isfinite(float(v)) for v in (x, y, 0 if z is None else z)):
            raise ValueError("x・y・z は有限の数値にしてください。")
        source = QgsCoordinateReferenceSystem(crs) if crs else dock._require_model_crs()
        if not source.isValid():
            raise ValueError(f"座標系が分かりません: {crs}")
        if z is None:
            status, z = locate_on_dem(self._resolve_dem(None), float(x), float(y), source)
            if status == "outside":
                raise ValueError("点は DEM の範囲外です。")
        return dock._coord_texts(float(x), float(y), source), z

    @staticmethod
    def _entry(kind, label, strike_deg, dip_deg, z):
        if (strike_deg is None) != (dip_deg is None):
            raise ValueError("strike_deg と dip_deg は両方渡すか、両方省いてください。")
        attitude = "" if strike_deg is None else f"{float(strike_deg)} {float(dip_deg)}"
        return build_entry(kind, label, attitude, z)

    @_operation
    def list_outcrops(self):
        dock = self._dock()
        rows = [self._outcrop_record(dock, r) for r in range(dock.cv_table.rowCount())]
        crs = dock._model_crs()
        return {"outcrops": [r for r in rows if r], "crs": crs.authid() if crs is not None else None}

    @_operation
    def add_outcrop(self, x, y, crs=None, z=None, strike_deg=None, dip_deg=None, kind=None, label=""):
        dock = self._dock()
        (first, second), z = self._position(dock, x, y, crs, z)
        entry = self._entry(kind, label, strike_deg, dip_deg, z)
        row = dock._append_row(entry_cells(entry, first, second))
        dock._after_table_change()
        return {"row": row + 1, "outcrop": self._outcrop_record(dock, row)}

    @_operation
    def update_outcrop(
        self, row, x=None, y=None, crs=None, z=None, strike_deg=None, dip_deg=None,
        kind=None, label=None, enabled=None,
    ):
        dock = self._dock()
        index = self._table_row(dock, row)
        if (x is None) != (y is None):
            raise ValueError("x と y は両方渡してください。")
        if any(v is not None for v in (x, z, strike_deg, dip_deg, kind, label)):
            old = self._outcrop_record(dock, index)
            if old is None:
                raise ValueError(f"{row} 行目は空か入力途中です。delete_outcrop で消して追加し直してください。")
            if x is not None:
                (first, second), z = self._position(dock, x, y, crs, z)
            else:
                first, second = dock._cell(index, 0), dock._cell(index, 1)
            entry = self._entry(
                kind if kind is not None else (None if label is not None else old["kind"]),
                old["label"] if label is None else label,
                old["strike_deg"] if strike_deg is None else strike_deg,
                old["dip_deg"] if dip_deg is None else dip_deg,
                old["z"] if z is None else z,
            )
            dock._write_cells(index, entry_cells(entry, first, second))
        elif self._outcrop_record(dock, index) is None:
            raise ValueError(f"{row} 行目は空か入力途中です。")
        if enabled is not None:
            dock._set_row_enabled(index, bool(enabled))
        dock._after_table_change()
        return {"row": row, "outcrop": self._outcrop_record(dock, index)}

    @_operation
    def delete_outcrop(self, row):
        dock = self._dock()
        dock._remove_table_row(self._table_row(dock, row))
        remaining = [self._outcrop_record(dock, r) for r in range(dock.cv_table.rowCount())]
        return {"remaining": sum(1 for r in remaining if r)}

    @_operation
    def import_outcrops(
        self,
        layer=None,
        dem=None,
        strike_field=None,
        dip_field=None,
        attitude_field=None,
        elevation_field=None,
        convention=CONVENTION_RHR,
        fill_table=True,
        kind_field=None,
        label_field=None,
        path=None,
        crs=None,
        x_field=None,
        y_field=None,
    ):
        """Fill the outcrop table from a point layer or a point file.

        Give exactly one of ``layer`` (a layer already in the project: object, ID or name) and
        ``path`` (a CSV / GPKG / GeoJSON / SHP file). A file path given as ``layer`` is not read;
        it fails with ``not_found`` and a message that points to ``path=``.
        """
        dock = self._dock()
        if convention not in CONVENTIONS:
            raise ValueError(f"convention は {CONVENTIONS} のどれかです。")
        if (layer is None) == (path is None):
            raise ValueError("layer か path のどちらか一方を渡してください。")
        dem_layer = self._resolve_dem(dem)
        target = working_crs(dem_layer)
        args = {
            "strike_field": strike_field,
            "dip_field": dip_field,
            "attitude_field": attitude_field,
            "elevation_field": elevation_field,
            "kind_field": kind_field,
            "label_field": label_field,
            "convention": convention,
            "fill_table": fill_table,
        }
        if path is None:
            try:
                points = self._find_layer(layer, QgsVectorLayer)
            except KeyError as exc:
                if isinstance(layer, (str, os.PathLike)) and os.path.isfile(layer):
                    raise KeyError(
                        f"{exc.args[0]} 「{layer}」はファイルです。ファイルのパスは path= で指定してください（layer= は読込済みのレイヤ用）。"
                    ) from None
                raise
            return self._import_points(dock, points, dem_layer, target, args)
        with PointFile(path, crs or target.authid(), x_field, y_field) as source:
            return self._import_points(dock, source.layer, dem_layer, target, args)

    def _import_points(self, dock, points, dem_layer, target, args):
        """Read ``points`` with the field arguments of ``import_outcrops`` and fill the table."""
        guessed = guess_fields([f.name() for f in points.fields()])
        attitude_field = args["attitude_field"]
        fields = {
            "elevation": args["elevation_field"] or guessed["elevation"],
            "strike": args["strike_field"] or (None if attitude_field else guessed["strike"]),
            "dip": args["dip_field"] or (None if attitude_field else guessed["dip"]),
            "attitude": attitude_field or (guessed["attitude"] if not guessed["strike"] else None),
            "kind": args["kind_field"] or guessed["kind"],
            "label": args["label_field"] or guessed["label"],
        }
        if not fields["strike"] and not fields["attitude"]:
            raise ValueError(
                "走向・傾斜の列を決められません。strike_field と dip_field（または attitude_field）を渡してください。"
                f" 列: {[f.name() for f in points.fields()]}"
            )
        outcrops, skipped = read_outcrops(
            points,
            points.getFeatures(),
            target,
            fields,
            args["convention"],
            elevation_of=lambda x, y: sample_dem(dem_layer, x, y, target),
        )
        if args["fill_table"] and outcrops:
            dock._fill_table(outcrops, target)
        result = self._outcrop_result(outcrops, skipped, target, fields=fields)
        if not outcrops:
            result["warnings"] = ["使える露頭がありませんでした。skipped に理由があります。"]
        return result

    @_operation
    def import_geotrail(self, source, dem=None, fill_table=True):
        dock = self._dock()
        dem_layer = self._resolve_dem(dem)
        if isinstance(source, str) and os.path.exists(source):
            layer = import_geotrail_package(source)["structures_layer"]
            if layer is None:
                raise ValueError("GeoTrail のパッケージに structures レイヤがありません。")
        else:
            layer = self._find_layer(source, QgsVectorLayer)
        names = [f.name() for f in layer.fields()]
        features = list(layer.getFeatures())
        versions = [f["schema_version"] for f in features] if "schema_version" in names else []
        error, schema_warnings = check_schema(names, versions)
        if error:
            raise ValueError(error)
        target = working_crs(dem_layer)
        outcrops, skipped, overturned = read_geotrail_outcrops(
            layer, features, target, lambda x, y: sample_dem(dem_layer, x, y, target)
        )
        warnings = list(schema_warnings)
        if outcrops:
            west = dock.st_declination.value()
            if west:
                outcrops = shift_to_table_basis(outcrops, west)
                warnings.append(
                    f"GeoTrail は真北基準です。磁気偏角（西 {west:g}°）が設定されているため、"
                    f"走向に +{west:g}° を足して測定値の基準で表に入れました（計算時に補正され真北に戻ります）。"
                )
            if fill_table:
                dock._fill_table(outcrops, target)
        if overturned:
            warnings.append(f"逆転層を {overturned} 点含みます。")
        result = self._outcrop_result(outcrops, skipped, target, overturned=overturned)
        result["warnings"] = warnings
        return result

    # ------------------------------------------------------------------
    # Models and trials
    # ------------------------------------------------------------------
    @staticmethod
    def _point_origins(trial_data):
        """``(table row, unit label)`` of each point the trial draws, in the layer's order.

        A boundary trial draws the points of its target boundary; other modes do not carry
        the table row, so both are None there.
        """
        if trial_data["mode"] != "boundary":
            return []
        params = trial_data["params"]
        rows = normalise_rows(params.get("outcrops") or [])
        return [(r[TABLE_ROW], r[LABEL]) for r in target_rows(rows, params.get("target_boundary", ""))]

    @staticmethod
    def _run_trial(dock, dem_layer, trial_data, save_json):
        """Execute the trial and describe it (group, JSON path, misfit of each outcrop)."""
        group_name = dock._execute_structure_trial(
            dem_layer, trial_data, save_json=save_json, executed_by="api"
        )
        last = dock._last_trial
        misfits = []
        origin = GeolRouteMapperAPI._point_origins(trial_data)
        for layer in QgsProject.instance().mapLayersByName(f"Outcrops_{group_name}"):
            for f in layer.getFeatures():
                if f["misfit_m"] is None:
                    continue
                row, unit = origin[f["no"] - 1] if f["no"] <= len(origin) else (None, None)
                # ``label`` is the number written on the map; ``row`` and ``unit_label`` say which input it was
                misfits.append({"label": f["label"], "no": f["no"], "row": row, "unit_label": unit, "misfit_m": f["misfit_m"]})
        return {
            "group_name": group_name,
            "active_trial": dock._active_trial,
            "mode": trial_data["mode"],
            "json_path": last["json_path"],
            "executed_by": "api",
            "misfit_m": {"max_abs": last["worst_misfit_m"], "per_outcrop": misfits},
            "warnings": last.get("warnings", []),
            "side_check": last.get("side_check"),
            "outlier_checks": last.get("outlier_checks"),
        }

    @_operation
    def run_planar_model(
        self,
        dem=None,
        model_name=None,
        x0=None,
        y0=None,
        z0=None,
        strike_deg=None,
        dip_deg=None,
        lat=None,
        lon=None,
        contour_interval=None,
        declination_west_deg=None,
        save_json=True,
    ):
        if (lat is None) != (lon is None):
            raise ValueError("lat と lon は、両方渡すか、両方省いてください。")
        dock = self._dock()
        dem_layer = self._resolve_dem(dem)
        dock.st_radio_planar.setChecked(True)
        _set_spins(
            (dock.st_contour_interval, contour_interval, "contour_interval"),
            (dock.st_declination, declination_west_deg, "declination_west_deg"),
        )
        if lat is not None and lon is not None:
            x0, y0 = dock._latlon_to_xy(float(lat), float(lon), working_crs(dem_layer))
        given = (x0, y0, z0, strike_deg, dip_deg)
        if any(value is None for value in given):
            missing = [name for name, value in zip(("x0", "y0", "z0", "strike_deg", "dip_deg"), given) if value is None]
            if len(missing) < len(given):  # a partial set must not be replaced by the table in silence
                raise ValueError(
                    f"x0・y0・z0・strike_deg・dip_deg は、すべて渡すか、すべて省いてください（不足: {', '.join(missing)}）。"
                )
            table = dock._planar_reference()
            if table is None:
                raise ModelInputError(
                    "平面の基準にする露頭がありません。",
                    "露頭テーブルに走向・傾斜のある行を入れるか、x0/y0/z0/strike_deg/dip_deg を渡してください。",
                )
            x0, y0, z0, strike_deg, dip_deg = table
        trial_data = {
            "model_name": (model_name or trial_groups.auto_model_name("planar")).strip(),
            "mode": "planar",
            "stratigraphy": dock.stratigraphy_for_run(),
            "contour_interval": dock.st_contour_interval.value(),
            "params": {
                "x0": float(x0),
                "y0": float(y0),
                "z0": float(z0),
                "strike_deg": float(strike_deg),
                "dip_deg": float(dip_deg),
            },
            "style": {"boundary_color": "#D32F2F", "contour_color": "#7B1FA2"},
        }
        get_model("planar").validate(trial_data["params"])
        dock._add_latlon(trial_data)
        dock._add_azimuth_correction(trial_data)
        return {**self._run_trial(dock, dem_layer, trial_data, save_json), "params": trial_data["params"]}

    @staticmethod
    def _positive_weight(weight):
        """The prior weight of target-boundary readings; ValueError when not positive and finite."""
        return _checked_boundary_weight({"boundary_weight": weight})

    def _boundary_params(
        self, dock, outcrops, target_boundary, attitude_labels, smoothness, suppress, weight, integration=None
    ):
        """``params`` of a boundary trial from the given rows (or the panel's table)."""
        rows = dock._read_boundary_outcrops() if outcrops is None else normalise_rows(outcrops)
        target = target_boundary
        if not target:
            candidates = boundary_labels(rows)
            if len(candidates) != 1:
                raise ModelInputError(
                    "対象境界を決められません。",
                    f"target_boundary を指定してください（候補: {'、'.join(candidates) or 'なし'}）。",
                )
            target = candidates[0]
        labels = default_attitude_labels(rows, target) if attitude_labels is None else list(attitude_labels)
        return {
            "outcrops": rows,
            "target_boundary": target,
            "attitude_labels": labels,
            "smoothness": check_smoothness(smoothness or DEFAULT_SMOOTHNESS),
            "suppress_outliers": bool(suppress),
            "boundary_weight": self._positive_weight(weight),
            "integration": check_integration(integration or DEFAULT_INTEGRATION),
        }

    @_operation
    def run_boundary_model(
        self,
        dem=None,
        outcrops=None,
        target_boundary=None,
        attitude_labels=None,
        model_name=None,
        contour_interval=None,
        declination_west_deg=None,
        save_json=True,
        smoothness=None,
        suppress_outliers=True,
        boundary_weight=None,
        integration=None,
    ):
        dock = self._dock()
        dem_layer = self._resolve_dem(dem)
        dock.st_radio_curved.setChecked(True)
        _set_spins(
            (dock.st_contour_interval, contour_interval, "contour_interval"),
            (dock.st_declination, declination_west_deg, "declination_west_deg"),
        )
        params = self._boundary_params(
            dock, outcrops, target_boundary, attitude_labels, smoothness, suppress_outliers, boundary_weight,
            integration,
        )
        get_model("boundary").validate(params)
        trial_data = {
            "model_name": (model_name or trial_groups.auto_model_name("boundary", params.get("target_boundary"))).strip(),
            "mode": "boundary",
            "stratigraphy": dock.stratigraphy_for_run(stratigraphy.triples_from_params(params)),
            "contour_interval": dock.st_contour_interval.value(),
            "params": params,
            "style": {"boundary_color": "#D32F2F", "contour_color": "#7B1FA2"},
        }
        dock._add_latlon(trial_data)
        dock._add_azimuth_correction(trial_data)
        return {
            **self._run_trial(dock, dem_layer, trial_data, save_json),
            "target_boundary": params["target_boundary"],
            "attitude_labels": params["attitude_labels"],
            "smoothness": params["smoothness"],
            "suppress_outliers": params["suppress_outliers"],
            "boundary_weight": params["boundary_weight"],
            "integration": params["integration"],
        }

    @_operation
    def run_curved_model(
        self,
        dem=None,
        model_name=None,
        control_points=None,
        outcrop_attitudes=None,
        contour_interval=None,
        declination_west_deg=None,
        save_json=True,
    ):
        dock = self._dock()
        dem_layer = self._resolve_dem(dem)
        dock.st_radio_curved.setChecked(True)
        _set_spins(
            (dock.st_contour_interval, contour_interval, "contour_interval"),
            (dock.st_declination, declination_west_deg, "declination_west_deg"),
        )
        if control_points is None and outcrop_attitudes is None:
            points, attitudes = dock._read_curved_rows(require_attitudes=True)
        else:
            attitudes = [list(row) for row in (outcrop_attitudes or [])]
            points = (
                [list(row) for row in control_points]
                if control_points is not None
                else [row[:3] for row in attitudes]
            )
        trial_data = {
            "model_name": (model_name or trial_groups.auto_model_name("curved")).strip(),
            "mode": "curved",
            "stratigraphy": dock.stratigraphy_for_run(),
            "contour_interval": dock.st_contour_interval.value(),
            "params": {
                "interpolation": "dip_constrained",
                "control_points": points,
                "outcrop_attitudes": attitudes,
            },
            "style": {"boundary_color": "#D32F2F", "contour_color": "#7B1FA2"},
        }
        dock._add_latlon(trial_data)
        dock._add_azimuth_correction(trial_data)
        return {**self._run_trial(dock, dem_layer, trial_data, save_json), "interpolation": "dip_constrained"}

    @_operation
    def list_trials(self):
        dock = self._dock()
        groups = trial_groups.list_trials(QgsProject.instance().layerTreeRoot())
        return {
            "active_trial": dock._active_trial,
            "trials": [g.name() for g in groups],
            "details": [
                {
                    "name": g.name(),
                    "visible": bool(g.isVisible()),
                    "summary": g.customProperty(trial_groups.SUMMARY_KEY, ""),
                }
                for g in groups
            ],
        }

    @staticmethod
    def _trial(dock, name):
        group = dock._trial_group(name)
        if group is None:
            raise KeyError(f"試行「{name}」が見つかりません。")
        return group

    @_operation
    def select_trial(self, trial_name, overlay=False):
        dock = self._dock()
        group = self._trial(dock, trial_name)
        dock._end_comparison()
        dock._active_trial = trial_name
        if overlay:
            group.setItemVisibilityChecked(True)
            shown = [g for g in trial_groups.list_trials(QgsProject.instance().layerTreeRoot()) if g.isVisible()]
            if len(shown) >= 2:
                dock._paint_comparison(shown)  # the same colours as the "重ねて表示" button
        else:
            dock.set_exclusive_hypothesis_visibility(trial_name)
        groups = trial_groups.list_trials(QgsProject.instance().layerTreeRoot())
        return {"active_trial": trial_name, "visible_trials": [g.name() for g in groups if g.isVisible()]}

    @_operation
    def delete_trial(self, trial_name):
        dock = self._dock()
        trial_groups.remove_trial(self._trial(dock, trial_name))
        dock._forget_trials([trial_name])
        dock.sync_hypothesis_groups()
        return {"deleted": trial_name}

    @_operation
    def reload_trial(self, json_path=None, trial_number=None, dem=None, stratigraphy_policy="keep"):
        dock = self._dock()
        if stratigraphy_policy not in ("keep", "replace"):
            raise ValueError("stratigraphy_policy は keep か replace にしてください。")
        if json_path is None:
            if trial_number is None:
                raise ValueError("json_path か trial_number のどちらかを渡してください。")
            json_path = os.path.join(dock._trials_dir(), f"trial_{int(trial_number):02d}.json")
        if not os.path.isfile(json_path):
            raise KeyError(f"試行 JSON が見つかりません: {json_path}")
        dem_layer = self._resolve_dem(dem)
        trial_data = load_trial_json(json_path)
        group_name = dock._execute_structure_trial(
            dem_layer, trial_data, save_json=False, executed_by="api"
        )
        before = dock.stratigraphy()
        dock._apply_trial_data_to_ui(
            trial_data, table_policy="append", stratigraphy_policy=stratigraphy_policy
        )
        different = not stratigraphy.same(trial_data["stratigraphy"], before)
        return {
            "group_name": group_name,
            "mode": trial_data.get("mode"),
            "json_path": json_path,
            "stratigraphy_differs": bool(different and (before["units"] or before["contacts"])),
            "stratigraphy_policy": stratigraphy_policy,
        }

    @_operation
    def plan_stratigraphy_model(
        self, dem=None, smoothness="standard", integration=DEFAULT_INTEGRATION, declination_west_deg=None
    ):
        dock = self._dock()
        plan = dock.plan_composition_for(
            self._resolve_dem(dem), smoothness=smoothness, integration=integration,
            declination_west_deg=declination_west_deg,
        )
        return {**{k: v for k, v in plan.items() if k != "ok"}, "runnable": plan["ok"]}

    @_operation
    def run_stratigraphy_model(
        self,
        dem=None,
        smoothness="standard",
        integration=DEFAULT_INTEGRATION,
        contour_interval=None,
        declination_west_deg=None,
        save_json=True,
        polygons=True,
    ):
        dock = self._dock()
        dem_layer = self._resolve_dem(dem)
        choices = {
            "smoothness": smoothness, "integration": integration, "interval": contour_interval,
            "declination_west_deg": declination_west_deg,
        }
        plan = dock.plan_composition_for(dem_layer, **choices)
        if plan["errors"]:
            raise ApiError(
                "invalid_stratigraphy", "\n".join(plan["errors"]),
                "plan_stratigraphy_model() の errors を直してから再実行してください。", errors=plan["errors"],
            )
        result = dock.run_composition_for(
            dem_layer, executed_by="api", save_json=save_json, polygons=bool(polygons), **choices
        )
        return {**result, "executed_by": "api"}

    @_operation
    def reload_composition(self, json_path=None, composition_number=None, dem=None):
        dock = self._dock()
        if json_path is None:
            if composition_number is None:
                raise ValueError("json_path か composition_number のどちらかを渡してください。")
            json_path = os.path.join(dock._trials_dir(), f"composition_{int(composition_number):02d}.json")
        if not os.path.isfile(json_path):
            raise KeyError(f"composition JSON が見つかりません: {json_path}")
        record = composition.load_composition_json(json_path)
        if dem is None and isinstance(record["dem"].get("name"), str):
            named = [
                layer for layer in QgsProject.instance().mapLayersByName(record["dem"]["name"])
                if isinstance(layer, QgsRasterLayer)
            ]
            dem = named[0] if len(named) == 1 else None
        dem_layer = self._resolve_dem(dem)
        plan, _ = composition.plan_for(record["stratigraphy"], record["outcrops"], composition.options_of(record))
        if plan["errors"]:
            raise ApiError(
                "invalid_stratigraphy", "\n".join(plan["errors"]),
                "記録の層序・露頭に errors があります。JSON を直すか、露頭表で作図し直してください。", errors=plan["errors"],
            )
        result = dock.reload_composition_for(dem_layer, json_path, executed_by="api")
        return {**result, "executed_by": "api"}

    @_operation
    def get_stratigraphy(self):
        return self._dock().stratigraphy_report()

    @_operation
    def set_stratigraphy(self, units=None, contacts=None):
        dock = self._dock()
        dock.set_stratigraphy({"units": units or [], "contacts": contacts or []})
        duplicates = stratigraphy.duplicate_priorities(dock.stratigraphy())
        return {
            **dock.stratigraphy_report(),
            "duplicate_priorities": [{"priority": value, "contacts": labels} for value, labels in duplicates],
            "warnings": [
                f"切断順 {value} が重複しています（{'、'.join(labels)}）。このままでは一括作図できません。"
                for value, labels in duplicates
            ],
        }

    @_operation
    def set_symbol_style(self, mode=DEFAULT_SYMBOL_MODE, layers=None):
        dock = self._dock()
        check_symbol_mode(mode)
        picked = self._picked_layers(layers)
        redrawn = restyle_marks(mode, stratigraphy.unit_colour_map(dock.stratigraphy()), picked)
        dock._refresh_markers()
        return {"mode": mode, "layers": redrawn}

    def load_trial_json(self, json_path, dem=None):
        """Older name of ``reload_trial``."""
        return self.reload_trial(json_path=json_path, dem=dem)

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    @staticmethod
    def _picked_layers(items):
        """Layers for ``items`` (see ``layer_select.resolve_layers``); ``None`` stays ``None``."""
        if items is None:
            return None
        return layer_select.resolve_layers(QgsProject.instance(), items)

    @_operation
    def export_vector(self, output_dir, layers, driver="GeoJSON"):
        if driver not in ("GeoJSON", "FlatGeobuf"):
            raise ValueError("driver は 'GeoJSON' か 'FlatGeobuf' です。")
        picked = layer_select.resolve_layers(QgsProject.instance(), layers)
        selected, skipped = layer_select.split_by_kind(picked, "vector")
        if not selected:
            raise ValueError("書き出せるベクタレイヤがありません（ラスタはベクタ出力の対象外です）。")
        dock = self._dock()
        paths = export_layers_to_vector(
            selected, output_dir, driver_name=driver, stratum_names=dock._stratum_names(selected)
        )
        warnings = [f"ベクタ以外のレイヤ {skipped} 件は対象外にしました。"] if skipped else []
        return {"paths": list(paths), "count": len(paths), "driver": driver, "warnings": warnings}

    @_operation
    def export_mbtiles(
        self, output_path, dem=None, extent=None, crs=None, min_zoom=None, max_zoom=None, layers=None
    ):
        picked = self._picked_layers(layers)
        dock = self._dock()
        canvas = dock.iface.mapCanvas()
        if extent is not None:
            rect, authid = self._to_extent(extent, crs, None)
            target_crs = (
                QgsCoordinateReferenceSystem(authid)
                if authid
                else canvas.mapSettings().destinationCrs()
            )
        elif dem is not None or dock.dem_combo.currentLayer() is not None:
            layer = self._resolve_dem(dem)
            rect, target_crs = layer.extent(), layer.crs()
        else:
            rect, target_crs = canvas.extent(), canvas.mapSettings().destinationCrs()
        z_min = int(min_zoom) if min_zoom is not None else dock.ex_z_min.value()
        z_max = int(max_zoom) if max_zoom is not None else dock.ex_z_max.value()
        export_to_mbtiles(
            output_path, extent=rect, crs=target_crs, min_zoom=z_min, max_zoom=z_max, layers=picked
        )
        drawn = picked if picked is not None else visible_layers(QgsProject.instance())
        write_mbtiles_attribution(output_path, credits_of(drawn))
        return {
            "path": output_path,
            "min_zoom": z_min,
            "max_zoom": z_max,
            "layers": [layer.name() for layer in drawn],
        }

    # ------------------------------------------------------------------
    # Print layout
    # ------------------------------------------------------------------
    def _print_plan(
        self, dock, paper, landscape, scale, dem, extent, crs, overlap_ratio=print_layout.OVERLAP_RATIO, panel=0.0
    ):
        """``(plan dict, area, scale)``; the same arithmetic as the Tab 3 label."""
        if paper not in print_layout.PAPERS:
            raise ValueError(f"paper は {list(print_layout.PAPERS)} のどれかです。")
        scale = int(scale)
        if scale <= 0:
            raise ValueError("scale は 1 以上の整数（縮尺の分母）です。")
        overlap_ratio = print_layout.check_overlap_ratio(overlap_ratio)
        if dem is not None or dock.dem_combo.currentLayer() is not None:
            dem_layer = self._resolve_dem(dem)
            target = self._to_extent(extent, crs, dem_layer.crs().authid())
        else:
            dem_layer, target = None, self._to_extent(extent, crs, None)
        canvas = dock.iface.mapCanvas()
        area = print_layout.resolve_print_area(
            dem_layer, target, (canvas.extent(), canvas.mapSettings().destinationCrs())
        )
        if area is None:
            raise ValueError("印刷する範囲を決められません。dem か extent を渡してください。")
        (x0, y0, x1, y1), metre_crs = area
        rows, cols = print_layout.plan_pages(
            x1 - x0, y1 - y0, scale, paper, bool(landscape), overlap_ratio=overlap_ratio, panel=panel
        )
        plan = {
            "paper": paper,
            "landscape": bool(landscape),
            "scale": scale,
            "overlap_ratio": overlap_ratio,
            "rows": rows,
            "cols": cols,
            "pages": rows * cols,
            "needs_confirmation": print_layout.needs_confirmation(rows, cols),
            "limit": print_layout.CONFIRM_ABOVE,
            "text": print_layout.plan_text(rows, cols),
            "area_m": {"width": x1 - x0, "height": y1 - y0},
            "crs": metre_crs.authid(),
        }
        return plan, area, scale

    @_operation
    def plan_print_layout(
        self,
        paper="A4",
        landscape=False,
        scale=5000,
        dem=None,
        extent=None,
        crs=None,
        overlap_ratio=print_layout.OVERLAP_RATIO,
        title=None,
        legend=None,
        layers=None,
        subtitle=None,
    ):
        picked = None if layers is None else self._picked_layers(layers)
        panel = map_legend.panel_width(QgsProject.instance(), picked, title or subtitle, legend)
        plan, _, _ = self._print_plan(
            self._dock(), paper, landscape, scale, dem, extent, crs, overlap_ratio, panel
        )
        return plan

    @_operation
    def create_print_layout(
        self,
        paper="A4",
        landscape=False,
        scale=5000,
        dem=None,
        extent=None,
        crs=None,
        allow_large=False,
        open_designer=False,
        layers=None,
        overlap_ratio=print_layout.OVERLAP_RATIO,
        declination_west_deg=None,
        name=None,
        title=None,
        subtitle=None,
        legend=None,
        fine_contours=True,
    ):
        picked = self._picked_layers(layers)
        dock = self._dock()
        panel = map_legend.panel_width(QgsProject.instance(), picked, title or subtitle, legend)
        plan, area, scale = self._print_plan(
            dock, paper, landscape, scale, dem, extent, crs, overlap_ratio, panel
        )
        west = dock.st_declination.value() if declination_west_deg is None else float(declination_west_deg)
        if not -90.0 <= west <= 90.0:
            raise ValueError("declination_west_deg は -90 から 90 の範囲です。")
        if plan["needs_confirmation"] and not allow_large:
            raise ApiError(
                "too_many_pages",
                f"{plan['pages']} 枚になります（上限 {plan['limit']} 枚）。",
                "縮尺・用紙・範囲を見直すか、allow_large=True で再実行してください。",
                planned=plan,
            )
        layout = print_layout.create_print_layout(
            QgsProject.instance(), area[0], area[1], paper,
            bool(landscape),
            scale,
            name=name or None,
            layers=picked,
            overlap_ratio=plan["overlap_ratio"],
            declination_west_deg=west,
            title=title,
            subtitle=subtitle,
            legend=legend,
            fine_contours=bool(fine_contours),
        )
        if open_designer:
            dock.iface.openLayoutDesigner(layout)
        return {"layout_name": layout.name(), "declination_west_deg": west, **plan}
