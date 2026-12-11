# 高雄 1 公尺體素城市

仿照 [warsaw-vibe-voxel](https://github.com/stared/warsaw-vibe-voxel)：把 OpenStreetMap 資料自動轉成 1 m 體素，用 three.js 在網頁上顯示，
加上汽車、機車、公車、輕軌與行人的模擬。

線上看：https://pasiwaai-maker.github.io/pasiwa/kaohsiung-voxel/

- 範圍：南到夢時代、北到高雄市立美術館、東到衛武營，西含亞灣與 85 大樓；約 5.4 × 8 km（43 km²）
- 格網旋轉 20°，對齊亞灣、苓雅、前鎮的街道（北邊三民、鼓山的街道接近正南北，會有些鋸齒）

## 資料夾

| 路徑 | 內容 |
|---|---|
| `data/raw/osm_compact_big.json` | 從 OSM API 抓的原始資料（以 22.625 N, 120.316 E 為原點的公尺座標，0.1 m 精度） |
| `scripts/aoi.py` | 範圍、原點、旋轉角、座標轉換 |
| `scripts/voxelize.py` | OSM → 1 km 區塊檔（地面、建物體素、推估街屋、騎樓、鐵皮、水塔、招牌、路燈、樹）＋路網 |
| `scripts/preview.py` | 把區塊檔解回俯視圖（`data/debug/preview.png`），用來檢查格式 |
| `../docs/kaohsiung-voxel/index.html` | 顯示端（單一檔案；Web Worker 在背景解碼與建模） |
| `../docs/kaohsiung-voxel/data/` | `meta.json`、`net.txt`（路網）、`c_<i>_<j>.txt`（48 個區塊，gzip + base64） |

## 執行

```sh
cd kaohsiung-voxel
python3 scripts/voxelize.py          # 需要 numpy、scipy、pillow；約 1–2 分鐘、記憶體 < 3 GB
python3 scripts/preview.py 4         # 選用：輸出俯視檢查圖
cd ../docs/kaohsiung-voxel && python3 -m http.server 8000   # 開 http://localhost:8000
```

## 哪些是真的、哪些是推估的

| 項目 | 來源 |
|---|---|
| 建物輪廓（約 6,900 棟） | OSM。高度依序取 `height` → `building:levels` × 3.2 m → 依建物類型估計；只有約 550 棟有高度或樓層資料 |
| 推估街屋（約 13 km² 的面積） | **程式生成**。OSM 在這區只畫了一部分建物，沒畫到的臨街地塊以 5 m 寬、11–19 m 深的透天街屋補上，大馬路旁較高（3–15 樓），巷弄較矮 |
| 騎樓、鐵皮加蓋、水塔、招牌、路燈、行道樹 | **程式生成**，依臨街位置與隨機種子產生，每次執行結果相同 |
| 道路、人行道、河川、港區、公園、輕軌、斑馬線、紅綠燈 | OSM |
| 道路標線 | 雙黃線依道路等級畫；車道線只在 OSM 有 `lanes` 的路段畫；路口範圍內清掉 |
| 車輛與行人 | 沿 OSM 路網隨機行駛，紅綠燈以固定週期切換，只模擬鏡頭附近 |

地下捷運站等 `layer < 0` 或 `location=underground` 的建物不畫。顯示端的「推估建物」按鈕可關掉所有程式生成的建物與附屬物件。

## 重新抓 OSM 資料

在瀏覽器裡對 `https://api.openstreetmap.org/api/0.6/map.json?bbox=西,南,東,北` 以 0.01° 分塊抓取
（lon 120.276–120.356、lat 22.586–22.666，加上東北角 lat 22.665–22.679、lon 120.296–120.356），
合併後轉成 `osm_compact_big.json` 格式：`{c: [lat0, lon0], w: [[id, tags, 差分座標 dm...]], r: [[id, tags, [[way id, role]]]], n: [[x, y, tags]]}`。
OSM API 有流量限制（429），每塊之間請等待；Overpass 也可以。

## 下一步

1. **補 OSM 建物**：到 OSM 補畫建物輪廓與樓層數，推估街屋就會被真實建物取代。
2. **真實高度**：取得內政部 1 m DSM 或三維建物 LOD1 後，可照華沙原作的方式與 OSM 交叉比對。
3. **衛武營、美術館等地標的屋頂形狀**：可在 OSM 補 `roof:shape`、`height`，或仿照原作加 `overrides.json` 手動修正。

資料 © OpenStreetMap contributors（ODbL）。
