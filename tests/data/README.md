# 測試用的真實資料

這個資料夾只放**從公開服務實際抓下來、未經修改**的回應，供 tests/ 檢查解析與判定邏輯。網站與資料庫不會讀這裡。

| 檔案 | 來源與查詢 | 抓取時間 | 內容 |
|---|---|---|---|
| `iem_metar_2026-10-28_2026-11-28.csv` | Iowa Environmental Mesonet `cgi-bin/request/asos.py?station=<RCTP/RCSS/RCFN>&data=metar&tz=Etc/UTC&format=onlycomma&latlon=no&elev=no&missing=M&trace=T&direct=no&sts=2026-10-28T00:00:00Z&ets=2026-11-28T08:00:00Z` | 2026-11-28 約 16:00（台北） | 每站整月的報文中，只留日落前後（RCTP、RCSS 08:15–10:10Z）與日出前後（RCFN 21:00–23:00Z）的 362 筆；IEM 原始回應各為 1649、1404、966 筆。檔案的 FNV-1a 32 位元雜湊 2534894923、長度 35106 bytes，和瀏覽器端計算的一致 |
| `iem_metar_special_cases_2026.csv` | 同上，`latlon=yes&elev=yes`，2026-01-01 至 2026-11-28 | 2026-11-28 | 從 RCTP、RCSS、RCFN 全年報文裡挑出的 13 筆特殊天氣：CAVOK、霧（FG、VV000）、雷雨與積雨雲（TS、CB）、靄（BR）、陣雨（SHRA、TCU） |
| `awc_metar_RCTP_2026-11-28.json` | aviationweather.gov `api/data/metar?ids=RCTP&format=json&hours=1` | 2026-11-28 07:53Z | AWC JSON 格式（rawOb 以 "METAR " 開頭、obsTime 為 epoch 秒） |

同一次查詢確認的事實（寫進 config/scoring.yaml 的註解）：
- IEM 的臺灣網（TW__ASOS）有資料的只有 RCTP、RCSS、RCFN、RCMQ、RCNN、RCKH、RCQC；嘉義 RCKU 的存檔只到 2014-03-10。
- 同一時間 AWC 查 RCKU、RCYU（花蓮）都沒有報文。
- IEM 給的機場標高：RCTP 33 m、RCSS 6 m、RCFN 41.09 m、RCMQ 200.6 m、RCNN 17.5 m、RCKH 9 m。
- IEM 每 IP 有流量限制（連續請求會回 429 "Too many requests"），程式每站一次請求、失敗等 5 秒重試一次。

測站觀測（文化大學、大屯山等）取自專案 2026-11-28 的備份（氣象署 O-A0003-001、O-A0001-001 的實際回應），直接寫在測試裡並註明時間。

## recorded/：GitHub runner 上錄下的原始回應（2026-11-28）

`tests/recorded.py` 用這些檔案回答測試裡的網路請求；錄不到的請求一律回錯誤（和服務連不上一樣），不會補值。

| 檔案 | 來源與查詢 | 備註 |
|---|---|---|
| `om_site_ecmwf_ifs025.json`、`om_site_ncep_gfs_seamless.json`、`om_site_dwd_icon_seamless.json` | Open-Meteo `/v1/forecast`，25.25 N 121.5 E（海拔 0 與 292 m 兩點），各模式單獨請求，地面＋各氣壓層 | IFS 的 975/950/900/800 hPa 整串是 null（`missing_levels` 的依據） |
| `om_path_3models.json` | Open-Meteo `/v1/forecast`，台北以西三點，三模式一次請求 | 光路用 |
| `om_aq.json` | Open-Meteo air-quality，25.2 N 121.5 E | 氣溶膠光學厚度、PM2.5 |
| `om_meta_*.json` | `https://api.open-meteo.com/data/<model>/static/meta.json` | 初始化與發布時間（實測延遲：IFS 8.03 h、GFS 5.58 h、ICON 3.40 h） |
| `iem_TW__ASOS.geojson` | IEM `geojson/network/TW__ASOS.geojson` | 8 站；RCKU 的 archive_end 為 2014-03-10 |
| `cwa_C-B0024-001_466910_30d.json` | 氣象署資料平台 C-B0024-001，StationID=466910、timeFrom 30 天前、DataType=stationObsTimes | 699 筆逐時觀測（2026-10-29 22:00 至 11-28 00:00）；只去掉空白，不含授權碼 |
| `terrarium_12_3429_1750.png` 等 4 張 | AWS Terrain Tiles `terrarium/12/{x}/{y}.png` | 淡水、大屯山一帶；外海存成 0 m，只有岸邊像素低於 0 |
| `gibs_black_marble_taipei_100px.png` | NASA GIBS WMS，`VIIRS_Black_Marble`、TIME=2016-01-01、BBOX=24.9,121.3,25.3,121.7、100×100 px | 城市燈光 |
| `site_attrs_2026-11-28.json` | 正式程式（`skyglow.terrain`）在 runner 上用 AWS 地形圖磚與 NASA 夜間燈光算出的 96 個座標屬性 | 管線測試只寫入北端 6 個座標的屬性，其餘座標沒有屬性、不預報 |
| `thb_cctvs_subset.xml` | 公路局 `cctvs.xml`（2026-11-27 版，共 2360 支）原文摘出 29 支：武嶺 8 公里內全部，加上設定檔與核准清單裡的其他鏡頭 | 鏡頭影像不入庫（隱私），測試用程式產生的 JPEG 只測影像處理流程 |

另外兩處是**為了測程式而建構的輸入**，不是觀測資料，用在哪裡都寫明：
- `test_cwa.py` 用 eccodes 組出小型 GRIB 訊息，測 WRF 解碼與最近格點；真實的 WRF 檔一個約 180 MB，無法入庫。
- `test_features.py` 用理想化的剖面測各項分數公式的單調性。
