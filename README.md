# 高雄亞灣 1 公尺體素城市

仿照 [warsaw-vibe-voxel](https://github.com/stared/warsaw-vibe-voxel) 的做法：把 OpenStreetMap 資料自動轉成 1 m 體素，用 three.js 在網頁上顯示。

- 中心：22.605156 N, 120.300962 E（前鎮區成功二路 × 復興三路，中鋼總部旁）
- 範圍：1800 × 1800 m（1 km 見方會漏掉北邊約 700 m 的 85 大樓與西邊的展覽館）
- 格網旋轉 20°：用 OSM 建物與道路邊的角度統計量出來的，讓牆面和街道對齊體素

## 資料夾

| 路徑 | 內容 |
|---|---|
| `data/raw/osm_compact.json` | 從 OSM API 抓下的原始資料（已轉成以中心點為原點的公尺座標，0.1 m 精度） |
| `scripts/aoi.py` | 範圍、中心、旋轉角、座標轉換 |
| `scripts/voxelize.py` | OSM → 地面分類 + 建物體素柱 + 樹木 + 標籤 + 輕軌路線 |
| `docs/index.html` | three.js 顯示端（單一檔案） |
| `docs/data/city.txt` | 產出的城市資料（gzip 後 base64） |
| `data/debug/topdown.png` | 俯視檢查圖 |

## 線上看（GitHub Pages）

Settings → Pages → Source 選「Deploy from a branch」，Branch 選 `main`、資料夾選 `/docs`，存檔。
約一分鐘後網址是 `https://<帳號>.github.io/<repo 名稱>/`。

## 執行

```sh
python3 scripts/voxelize.py          # 需要 numpy、scipy、pillow；約 2 秒
cd docs && python3 -m http.server 8000  # 開 http://localhost:8000
```

## 重新抓 OSM 資料

在瀏覽器裡對 `https://api.openstreetmap.org/api/0.6/map.json?bbox=西,南,東,北` 分 3×3 塊抓取
（範圍：lon 120.293178–120.308746、lat 22.597921–22.612391，請擴大到涵蓋 1.8 km 旋轉後的四角），
合併後轉成 `osm_compact.json` 的格式：`{w: [[id, tags, 差分座標 dm...]], r: [[id, tags, [[way id, role]]]], n: [[x, y, tags]]}`。
Overpass 也可以，但抓取當天公用伺服器都失效。

## 建物高度從哪來

依序採用：OSM `height` → `building:levels` × 3.2 m → 依建物類型估計（透天 12 m、公寓 24 m、工業 11 m…）。
目前 276 棟中只有 80 棟有高度或樓層資料，196 棟是估的。

## 下一步

1. **補建物**：OSM 在這區只有約 280 棟建物輪廓，很多透天街廓是空的。可以直接到 OSM 補畫（所有人受惠），或改用內政部的三維建物模型。
2. **真實高度**：取得內政部 1 m DSM／三維建物 LOD1 後，可以照華沙原作「光達與 OSM 交叉比對」的做法。
3. **手動修正**：仿照原作的 `overrides.json`，以 OSM id 為鍵，修正立面顏色、招牌等細節。

資料 © OpenStreetMap contributors（ODbL）。
