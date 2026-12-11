# PRD: GeolRouteMapper

## 1. 概要
- 一言で何を作るか: 地質踏査向けのベースマップ自動生成、地層等高線・地質境界線（$\Delta Z = 0$）モデリング、複数仮説の排他的比較、およびスマホ地図アプリ向けオフライン出力を一体化した QGIS 3.28+ プラグイン。
- 解決する課題: 地質踏査の準備（等高線・陰影起伏・沢・道路の整理）、単斜・褶曲構造の境界線予測（V字谷の法則を含む地形との交線抽出）、複数構造仮説の比較、現地用オフライン地図（GeoJSON / FlatGeobuf / MBTiles）の出力を一貫して行う作業の自動化。
- 期待される成果: DEM レイヤの入力から、調査用ベースマップの生成、平面/曲面構造モデルの作図と `trial_NN.json` による再現、および `EPSG:4326` ベクタ / MBTiles 出力までを単一ドック UI で完結できる。

## 2. 対象ユーザー
| ユーザー | 目的 | 主な操作 | 成功の定義 |
|---|---|---|---|
| 地質調査者・研究者・学生 | 踏査前後のルートマップ作成と構造仮説の検証 | DEM 選択、ベースマップ生成、露頭座標・走向傾斜入力、仮説比較、モバイル出力 | 1 画面の 3 タブ操作で等高線・沢・道・境界線・MBTiles をエラーなく出力できる |

## 3. スコープ
### 実装済み機能（MVP）
- **Tab 1: ベースマップ生成** (`core/basemap_generator.py`)
  - 地理座標系 DEM の最寄り WGS 84 UTM 投影座標系への自動再投影（`ensure_projected_dem()`）
  - 処理範囲を地図上で矩形または自由ポリゴンとして描画し、DEM と取得道路を同じ形状で切り抜く
  - 出力レイヤ名の接頭辞と保存先フォルダを任意指定し、等高線の主曲線・計曲線の色を個別設定
  - 等高線生成（`gdal:contour` + `QgsRuleBasedRenderer` による計曲線/主曲線スタイル）
  - 陰影起伏ラスタ生成（`gdal:hillshade`、不透明度 40%）
  - 沢・水系抽出（GRASS `r.fill.dir` → `r.watershed` → `r.to.vect`）
  - 道路取得（Overpass API タイムアウト 15 秒 + ローカル GeoJSON/GML ファイル選択フォールバック）
  - `Basemap` グループ登録（道路、沢、等高線、陰影起伏）
- **Tab 2: 地層等高線・境界線試行** (`core/structure_modeler.py`)
  - 平面モデル（単斜構造）：基準露頭 $(x_0, y_0, z_0)$ と RHR 走向 `0–360°`・傾斜 `0–90°`（水平・垂直ガード付き）
  - 曲面モデル（褶曲・複数露頭）：傾斜制約付き加重最小二乗補間（`dip_constrained`）および `scipy.interpolate.Rbf`（`thin_plate`, `multiquadric`, `cubic`, `linear`）
  - 地層等高線と地質境界線（$\Delta Z = Z_{\text{terrain}} - Z_{\text{stratum}} = 0$）抽出
  - 仮説グループ `Trial_NN_<model name>` 登録とラジオボタンによる排他的表示切替
  - `geol_trials/trial_NN.json` への自動保存と JSON からの再読込・再描画
- **Tab 3: アプリ出力** (`core/exporter.py`)
  - 表示中ベクタレイヤの `EPSG:4326` UTF-8 **GeoJSON** / **FlatGeobuf** 一括出力（`stroke_color`, `stroke_width`, `stratum_name` 属性付与）
  - 表示中レイヤの **MBTiles** 出力（`native:tilesxyzmbtiles` / `qgis:tilesxyzmbtiles`、デフォルト Z12–Z17）

### 非対象（Non-goals）
- 垂直層（dip = 90°）または逆転層の $z(x, y)$ 一価関数としての平面ラスタ生成（`strike_dip_to_normal()` で `ValueError` を送出）
- モバイル地図アプリ側のビューア実装

### 拡張候補（未実装）
- 2 点測線の断面プロファイル可視化 UI（`extract_cross_section_profile()` は `core/structure_modeler.py` に実装済み、Tab 2 への UI 統合は未実装）
- プラグイン専用アイコン画像（`metadata.txt` の `icon=` は現在空欄）

## 4. ユーザーストーリーと受け入れ基準
### US-001: 調査用ベースマップ自動生成
- As a 地質調査者, I want DEM から等高線・陰影起伏・沢・道路を一括生成したい, so that 踏査用ベースマップを素早く準備できる。
- 受け入れ基準:
  - WHEN 地理座標系（度単位）の DEM を入力してベースマップ生成を実行する THEN システムは `gdal:warpreproject` で最寄りの WGS 84 UTM 投影座標系へ自動再投影してから処理を行う
  - WHEN ベースマップ生成が完了する THEN レイヤツリーに `Basemap` グループが 1 つ登録される
  - WHEN Overpass API がタイムアウト（15 秒）または失敗する THEN ユーザーへ警告を表示し、ローカル道路ファイル（GeoJSON/GML/GPKG）選択フォールバックを呼び出す
  - WHEN 地図上で矩形または自由ポリゴンを描いて指定する THEN DEM と道路は図形の内側に切り抜かれ、自由ポリゴンでは外側の DEM セルを NoData とする
  - WHEN 出力名または保存先を指定して生成する THEN 指定値をレイヤ名とファイル名・保存場所へ反映し、等高線2種の色は別々に適用する
  - WHEN プロジェクト設定を保存して再度開く THEN 範囲形状・描画モード・出力名・保存先が復元される
- 検証方法:
  - 手動確認: QGIS Desktop 実機で実 DEM を用いて `Basemap` グループとオフラインフォールバックを確認（未実施・`TASKS.md` 管理）
  - 自動テスト: `tests/test_structure_modeler.py` の `test_consecutive_geographic_dem_reprojection_no_lock` で連続 UTM 再投影を検証

### US-002: 地質構造モデリング・仮説比較・JSON 再再現
- As a 地質調査者, I want 平面・曲面モデルで地層等高線と地質境界線（$\Delta Z = 0$）を作図し比較したい, so that 複数の構造仮説を地形と照合できる。
- 受け入れ基準:
  - WHEN 有効な DEM と RHR 走向（`0–360°`）・傾斜（`0–90°` 未満）を指定して実行する THEN `Trial_NN_<model name>` グループが追加され、他の `Trial_*` グループが非表示になり、パラメータが `geol_trials/trial_NN.json` に保存される
  - WHEN 傾斜角に `90°` 以上または範囲外の走向を指定する THEN `strike_dip_to_normal()` が `ValueError` を送出して特異点を拒否する
  - WHEN 保存済み `trial_NN.json` を読み込んで再描画する THEN UI パラメータが復元され同一モデルの境界線が再生成される
- 検証方法:
  - 手動確認: QGIS Desktop 実機でラジオボタン排他切替と JSON 復元を確認（未実施）
  - 自動テスト: `tests/test_structure_modeler.py` の V 字谷の法則テスト、傾斜制約付き断面テスト、JSON ラウンドトリップテストで検証

### US-003: スマホ地図アプリ向け二段出力
- As a 地質調査者, I want 表示中の地質境界線と背景地図を GeoJSON/FlatGeobuf および MBTiles へ出力したい, so that 現地スマホ地図アプリでオフライン閲覧できる。
- 受け入れ基準:
  - WHEN 表示中ベクタレイヤを指定ディレクトリへ出力する THEN `EPSG:4326` UTF-8 の `.geojson` または `.fgb` が生成され、`stroke_color`・`stroke_width`・`stratum_name` 属性が付与される
  - WHEN 範囲基準 DEM（またはキャンバス範囲）とズーム範囲（Z12–Z17 等）を指定して MBTiles 出力を実行する THEN 指定パスに `.mbtiles` ファイルが生成される
- 検証方法:
  - 手動確認: QGIS Desktop 実機で実データ出力とモバイル読み込みを確認（未実施）
  - 自動テスト: `test_export_vector_with_style_and_mbtiles` で GeoJSON/FlatGeobuf 実出力および MBTiles 呼び出し（モック）を検証

## 5. 制約
- 技術的制約: QGIS 3.28 LTR 以降（`metadata.txt`: `qgisMinimumVersion=3.28`）、PyQt5 / GDAL / GRASS / NumPy / SciPy が QGIS Python 環境に存在すること
- セキュリティ・プライバシー: 外部通信は Overpass API（`https://overpass-api.de/api/interpreter`）への道路取得クエリのみ（認証情報なし）
- 互換性: QGIS 3.28 (`grass7:` / `qgis:`) と QGIS 3.36+/3.44 (`grass:` / `native:`) の Processing アルゴリズム ID 差異を `resolve_algorithm_id()` で吸収

## 6. 成功指標
- 定量的な指標: 全単体テスト（`tests/test_structure_modeler.py` 8 件）がパスし、境界線抽出精度が V 字谷解析解に対し `< 1 pixel` 誤差であること
- 定性的な確認方法: QGIS Desktop 実機でベースマップ生成・仮説切替・GeoJSON/FlatGeobuf/MBTiles 出力が一連で動作すること

## 7. Open Questions
- 詳細は `docs/MEMORY.md` の「5. Open Questions」を参照。

---
- 最終更新日: 2026-12-05
- 更新理由: `/project-docs` 整備および v2.0 改善仕様書ベースラインとの整合（ASA-228）

## 8. v2.0 仕様ベースライン（2026-12-05）
- **基本方針**: 計算・反復処理はプラグインが担い、地層区分や境界線の最終仕上げは人間＋QGIS 標準機能に委ねる。既存の 3 タブ構成・アルゴリズム・`<project>_geol/` 出力互換を維持する。
- **4 つの拡張柱**:
  1. **調査前ワークフロー（Loop A）の最短化**: Tab 1 から Tab 3 出力へ直結するショートカット。
  2. **観察岩相（`raw_lithology`）と地質単元（`unit_label`）の分離運用**: 2 列読込により QGIS 上で柔軟に再分類可能にする。
  3. **非境界露頭（`dip_only`）の勾配制約活用**: 境界点（位置＋任意勾配）と `dip_only` 露頭（勾配重み `w_dip`）を分離してモデリングへ反映する。
  4. **岩相分布図の下書き生成（Tab 3-A）**: 採用モデルを新しい順（優先度順）に重ね、切断関係を反映した仮境界線・仮岩相ポリゴンを生成する。
- **v2.0 Non-Goals**: プラグイン独自の露頭マスタ DB、専用岩相凡例エディタ、ステレオネット解析、専用構造ドメイン／GPX 管理は組み込まない。
