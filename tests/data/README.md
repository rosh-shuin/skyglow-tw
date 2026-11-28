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
