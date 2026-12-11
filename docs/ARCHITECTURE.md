# ARCHITECTURE: GeolRouteMapper

## 1. システム概要
- 全体像: GeolRouteMapper は QGIS Desktop 内で動作する Python プラグインであり、エントリーポイント（`__init__.py`, `plugin_main.py`）、3 タブ構成のドック UI（`ui/main_dock.py`）、および 4 つのコア処理モジュール（`core/basemap_generator.py`, `core/structure_modeler.py`, `core/exporter.py`, `core/utils.py`）で構成される。
- 主要な処理の流れ: ユーザーが `GeolRouteMapperDockWidget` から DEM レイヤや構造パラメータを入力すると、`core/utils.py` が CRS 確認・UTM 自動再投影を行い、`basemap_generator` または `structure_modeler` が GDAL/GRASS/NumPy/SciPy を用いてラスタ・ベクタを生成し、`QgsProject` のレイヤツリーへグループ登録する。出力時は `exporter` が表示中レイヤを `EPSG:4326` ベクタまたは MBTiles へ書き出す。

## 2. 技術スタック
| 領域 | 採用技術 | 選定理由 | 代替案 | 採用しない理由 |
|---|---|---|---|---|
| プラグイン基盤 | QGIS Python API (`qgis.core`, `qgis.gui`, `processing`) | QGIS 3.28+ 標準 API との統合 | スタンドアロン GIS アプリ | QGIS プロジェクト/レイヤパネルとの直接連携が目的のため |
| UI | `qgis.PyQt` (`QDockWidget`, `QTabWidget`) | QGIS バンドル Qt との互換性維持 | Qt Designer `.ui` ファイル | 動的な仮説ラジオボタンリストやテーブル操作を Python で直接制御するため |
| 数値・空間補間 | `osgeo.gdal`, `numpy`, `scipy.interpolate.Rbf` | QGIS Python 同梱ライブラリで高速な格子演算・RBF 補間が可能 | 純 Python 実装 | 計算性能と数値精度が不十分 |
| 外部データ | `urllib.request` (Overpass API) | 追加依存なしで OSM 道路取得が可能 | `requests` | 標準ライブラリのみで完結させ、オフライン時フォールバックを容易にするため |

## 3. ディレクトリ構成
```text
geol_route_mapper/
├── __init__.py                  # classFactory(iface) エントリーポイント
├── plugin_main.py               # GeolRouteMapperPlugin (メニュー・ツールバー・ドックライフサイクル)
├── metadata.txt                 # QGIS プラグインメタデータ (qgisMinimumVersion=3.28)
├── AGENTS.md                    # AI エージェント向け案内 (docs/ 参照)
├── README.md / README.ja.md     # バイリンガル概要・導入手順
├── reinstall.ps1 / reinstall.bat# 単体テスト実行・QGIS 配備・dist/ ZIP 生成
├── docs/                        # 設計・運用ドキュメント群 (SSOT)
├── core/
│   ├── __init__.py
│   ├── basemap_generator.py     # 等高線・陰影起伏・GRASS 沢・Overpass/ローカル道路・グループ登録
│   ├── structure_modeler.py     # RHR 法線変換・平面/傾斜制約/RBF・ΔZ=0 抽出・断面・JSON 永続化
│   ├── exporter.py              # スタイル属性付与 GeoJSON/FlatGeobuf・MBTiles 出力
│   └── utils.py                 # ログ・messageBar・Processing ID 解決・UTM 自動再投影
├── ui/
│   ├── __init__.py
│   └── main_dock.py             # GeolRouteMapperDockWidget (3 タブ UI)
├── tests/
│   └── test_structure_modeler.py# QGIS ヘッドレス単体テスト (8 件)
└── dist/
    └── geol_route_mapper.zip    # 配布用プラグイン ZIP
```
- 置いてはいけないファイル: `tests/`, `dist/`, `.git/`, `__pycache__/`, `.pytest_cache/`, `.gitignore`, `reinstall.*` は `reinstall.ps1` の配布 ZIP 作成時に除外される（注: `docs/` は現在 `$ExcludeDirs` に含まれていないため、配布 ZIP へ含めたくない場合は `reinstall.ps1` の更新が必要）。

## 4. データフロー
- **ベースマップ生成**: DEM → `ensure_projected_dem()` (必要時 `gdal:warpreproject`) → 指定範囲の切り抜き（矩形/自由ポリゴン） → `generate_contours()` (`gdal:contour`) / `extract_streams()` (`r.fill.dir` → `r.watershed` → `r.to.vect`) / `generate_hillshade()` (`gdal:hillshade`) / `fetch_osm_roads()` (Overpass API またはローカルファイル、範囲指定時は同じ形状で切り抜き) → `create_basemap_groups()` で `Basemap` グループへ登録。
- **構造モデリング**: DEM + 露頭パラメータ → 平面 (`create_planar_stratum_raster`) または曲面 (`create_dip_constrained_stratum_raster` / `create_curved_stratum_raster`) により $Z_{\text{stratum}}$ GeoTIFF 生成 → `compute_delta_z_raster()` ($\Delta Z = Z_{\text{terrain}} - Z_{\text{stratum}}$) → `extract_stratum_contours_and_boundary()` (`gdal:contour` + `-fl 0`) → `register_hypothesis_group()` (`Trial_NN_<model name>`) → `save_trial_json()` (`geol_trials/trial_NN.json`)。
- **アプリ出力**: レイヤツリーから可視レイヤを走査 → ベクタは `_clone_with_style_attributes()` でメモリ複製し `QgsVectorFileWriter.writeAsVectorFormatV3()` で `EPSG:4326` 出力 / MBTiles は `native:tilesxyzmbtiles`（または `qgis:tilesxyzmbtiles`）を実行。

## 5. データモデル
| エンティティ | 主要フィールド | 型 | 制約 | 関係 |
|---|---|---|---|---|
| `trial_NN.json` | `trial_index`, `created_at`, `model_name`, `mode`, `contour_interval`, `params`, `style`, `group_name`, `dem_source` | JSON Object | `mode` 必須（`"planar"` or `"curved"`） | `geol_trials/trial_NN.json` に保存 |
| `planar` params | `x0`, `y0`, `z0`, `strike_deg`, `dip_deg` | float | `strike_deg` ∈ `[0, 360]`, `dip_deg` ∈ `[0, 90)` | `trial_NN.json` の `params` |
| `curved` params | `interpolation`, `control_points`, `outcrop_attitudes` | str, list | `dip_constrained` は露頭 ≥ 1、RBF は点 ≥ 3 | `trial_NN.json` の `params` |
| エクスポートベクタ属性 | `stroke_color`, `stroke_width`, `stratum_name` | String(16), Double, String(128) | 既存フィールドが無い場合に自動追加 | 出力 GeoJSON / FlatGeobuf の全地物 |

## 6. 外部サービス
| サービス | 用途 | 認証方式 | 失敗時の挙動 | レート制限・コスト上の注意 |
|---|---|---|---|---|
| Overpass API (`https://overpass-api.de/api/interpreter`) | DEM 範囲内の OSM `way["highway"]` 取得 | なし | `timeout=15` 秒または通信エラー時に `notify_user()` で警告し、`fallback_file_picker`（ローカル GeoJSON/GML/GPKG）へ切替 | 公開エンドポイントのため過大な範囲での連続実行を避ける |

## 7. 状態管理
- 仮説グループ一覧は `QgsProject.instance().layerTreeRoot()` の `addedChildren` / `removedChildren` シグナルに連動し、`sync_hypothesis_groups()` が `Trial_*` グループを動的スキャンしてラジオボタンを再構築する。
- 中間生成ファイル（UTM 再投影 DEM、沢・道路ベクタ、$\Delta Z$ ラスタ、境界 GPKG）は `tempfile.mkdtemp()` 配下に出力される（`output_dir` 未指定時）。
- 試行パラメータはプラグイン親ディレクトリの `geol_trials/trial_NN.json` に永続化される。

## 8. エラー処理とログ
- ログ出力: `core/utils.py` の `log_info()` / `log_error()` により `QgsMessageLog`（タグ `GeolRouteMapper`）へ記録。
- ユーザー通知: `notify_user()` により `iface.messageBar()` へ表示。UI ハンドラでは `QApplication.setOverrideCursor(Qt.WaitCursor)` を `try ... finally` で復元する。

## 9. 拡張性
- 断面プロファイル抽出関数 `extract_cross_section_profile()` は `core/structure_modeler.py` に実装済みであり、今後 Tab 2 へ 2 点測線 UI を追加する際の境界として利用できる。

---
- 最終更新日: 2026-11-28
- 更新理由: `/project-docs audit` により `reinstall.ps1` の ZIP 除外対象（`docs/` 未除外）の記述を実態に合わせて修正

## 追加モジュール（2026-12-04）
| モジュール | 責務 |
|---|---|
| `core/attitude.py` | 走向・傾斜の表記変換 |
| `core/interpolation.py` | NumPy の曲面モデル（2 点間、勾配条件付き RBF、線の平行移動）と制御点の検証 |
| `core/outcrop_import.py` | 点地物からの露頭読込 |
| `ui/map_tools.py` | 矩形指定ツール |

`trial_NN.json` の追加キー（省略可）: `crs`, `extent`, `elev_min`, `elev_max`, `intersections`, `params.alpha`, `params.rbf_sigma`, `params.regularization`, `params.line_xy`。

## v2.0 拡張（2026-12-05）
- **試行 JSON v2（`geol_trials/trial_NN.json`）**: `schema_version: 2` として `trial_id`, `magnetic_declination_deg`, `dip_only_weight`（既定 `0.5`）, `outcrops[]`（`role`: `"boundary"` / `"dip_only"`, `unit_label`, `raw_lithology`）を保存し、v1 JSON 読込時は欠損キーにデフォルト値を補完する（後方互換）。
- **位置・勾配分離モデリング（`core/interpolation.py`, `core/structure_modeler.py`）**: 位置拘束集合 $P$（`boundary`）と勾配拘束集合 $G$（$P$ の姿勢＋`dip_only` 露頭、重み `dip_only_weight`・最大距離 `dip_only_max_distance`）を分離し、`planar`（重み付き平均法線オプション）・`dip_constrained`（2 段階 IDW）・`hermite_rbf` で共通の垂直層ガードを維持する。
- **岩相スタック永続化（予定）**: Tab 3-A の優先度スタックを `<project>_geol/lithology_stack.json` と同期する。
