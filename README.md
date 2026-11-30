# skyglow-tw：火燒雲・雲海・琉璃光 每小時預報

每小時用三個全球數值模式（ECMWF IFS、NOAA GFS、DWD ICON）預估台灣 96 個攝影點未來 24 小時的日出火燒雲、日落火燒雲、日出雲海與琉璃光，並用機場報文、氣象署測站與公路局鏡頭回頭檢查準不準。

網頁：<https://rosh-shuin.github.io/skyglow-tw/>

## 網頁

| 頁面 | 內容 |
|---|---|
| `index.html` 總覽 | 四種景觀各列分數最高的 5 個點 |
| `fire-sunrise.html`、`fire-sunset.html`、`sea.html`、`glaze.html` | 每種景觀一頁（建網頁時由 `index.html` 換上各自的標題產生），依北、中、南、東部與試算表的排名列出所有點；點開看各模式分數、組成、光路、歷史與該點的官方直播連結 |
| `ops.html` 判讀與資料 | 系統狀態、資料來源、額度、鏡頭核准、人工抽查 |

每一頁右上角的下拉選單可切換頁面。資料超過 90 分鐘沒更新時，頁面頂端會顯示警告。

## 預報地點

`config/spots.csv` 是〈四種天氣景觀攝影點 GPS〉試算表的原樣內容（160 列：4 種景觀 × 4 個區域 × 排名）。同一座標的列合成一個地點，座標相差不到 0.001°（約 100 m）也視為同一點（只有「頂石棹」與「阿里山石棹周邊」相距 40 m 這一組），共 96 個地點；每一列仍各自出現在對應景觀與區域的排名裡。

地點屬性不手填，全部由公開資料算出（`src/skyglow/terrain.py`），結果存在狀態檔的 `site_attrs.json`，試算表改變才重算：

| 屬性 | 來源 | 算法 |
|---|---|---|
| 海拔 | AWS Terrain Tiles（terrarium，zoom 12，約 35 m 一格） | 雙線性內插 |
| 地平線仰角 | 同上，zoom 10 | 每 5° 一條射線、到 80 km，計入地球曲率與大氣折射（k = 0.13）；日出、日落方向被山擋住超過 1° 開始扣分，6° 以上扣到一半 |
| 離海岸距離、地點類型 | 同上 | 500 m 以上為山區；5 km 內有海為海岸 |
| 腳下城市燈光（琉璃光用） | NASA GIBS `VIIRS_Black_Marble`（2016 年合成） | 30 km 內、比地點低 200 m 以上的燈光總和 ÷ 台北車站周圍 25 km 的燈光，上限 1 |

讀不到資料的地點不預報、不給猜測值，6 小時後重試；原因列在判讀與資料頁。

## 資料來源

| 資料 | 用途 | 狀態 |
|---|---|---|
| Open-Meteo：ECMWF IFS 0.25°、NOAA GFS、DWD ICON | 雲量、濕度、各氣壓層剖面、降水；光路沿線雲量 | 公開分數的三個成員 |
| Open-Meteo Air Quality（CAMS） | 氣溶膠光學厚度、PM2.5 | 公開分數 |
| Open-Meteo Single Runs API | 過去的模式預報，用來重播歷史、累積驗證樣本 | 依額度補缺的日子（每晚，與放得下時的每小時） |
| 氣象署 WRF 3 km（S3 開放資料） | 雲海與火燒雲的背景成員 | 背景，回測證明有幫助才納入 |
| meteoblue（選填金鑰） | 雲量背景成員 | 背景 |
| 氣象署測站觀測、C-B0024-001 30 天逐時歷史 | 雲海、琉璃光的實況標註（上下測站濕度對比） | 標註 |
| IEM 機場報文（METAR）與機場清單 `TW__ASOS` | 火燒雲的實況標註；機場由清單自動挑選（仍在報文、60 km 內、高差 1,500 m 內） | 標註 |
| 公路局 CCTV 快照 | 事件窗內擷取影像特徵，供判讀與抽查 | 標註 |

## 每小時自動執行

GitHub 的排程是盡力而為，不保證準時，在這個 repo 更是常常不觸發：2026-11-28 第一次上傳（11:19）到 20:58 只觸發一次（晚 41 分鐘）；改成每小時三個時段後，21:51 到隔天 07:12 也只觸發一次（05:38）。所以現在有四層：

1. `hourly.yml` 每小時排十二次（第 2、7、12…57 分，避開 :00、:15、:30、:45 這些最擁擠的時間）。
2. 每次先跑 `guard`：這個鐘點已經有一次預報成功（或正在跑）就跳過，多次觸發只多花幾秒。`guard` 也呼叫 GitHub 的「啟用 workflow」API，重設公開 repo 60 天無活動就停用排程的計時。
3. 擷取鏡頭的 `capture` 工作在日出、日落前後與琉璃光的夜裡會連續跑一小時以上；它在每個整點過 5 分檢查這個鐘點有沒有 hourly，沒有就自己啟動一次（`src/skyglow/kick.py`）。白天沒有事件窗的時段（大約 09–15 時）沒有擷取工作，這一層幫不上。
4. **外部觸發（目前沒有設；要「絕對」每小時，這一層必須設）**。以 [cron-job.org](https://cron-job.org/)（免費，支援自訂 POST、header 與 body）為例：
   - GitHub → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token。Repository access 選 **Only select repositories** → `rosh-shuin/skyglow-tw`；Permissions → Repository permissions → **Actions: Read and write**（其他都不用）。到期日依需要設定，到期前要換新。
   - cron-job.org 新增 cronjob：
     - URL：`https://api.github.com/repos/rosh-shuin/skyglow-tw/actions/workflows/hourly.yml/dispatches`
     - 排程：每小時第 9 分
     - Advanced → Request method：`POST`；Headers：`Authorization: Bearer <你的 token>`、`Accept: application/vnd.github+json`、`Content-Type: application/json`；Request body：`{"ref":"main"}`
   - 存檔後按 Test run，GitHub 回 `204` 就成功（Actions 分頁會出現一筆 `workflow_dispatch` 的 hourly）。
   - 這個 token 只能操作這個 repo 的 Actions，不能改程式碼；外洩時到同一頁刪除即可。
   - 也可以用自己一直開著的電腦排程（例如已裝好並登入 `gh` 的 runner 主機）：每小時執行 `gh workflow run hourly.yml -R rosh-shuin/skyglow-tw`。
5. 檢查方式：判讀與資料頁的「最近的執行」與「近 7 天每小時執行」；資料超過 90 分鐘沒更新時網頁頂端會警告。

手動補跑：Actions → hourly → Run workflow（勾 `force` 會忽略「這個鐘點已經做過」）。

## 一次性設定

1. Settings → Pages → Source 選 **GitHub Actions**。
2. Settings → Secrets and variables → Actions：

   | 名稱 | 種類 | 用途 |
   |---|---|---|
   | `CWA_API_KEY` | Secret | 氣象署測站觀測與 30 天歷史（WRF 不需要） |
   | `SKYGLOW_VIEW_KEY` | Secret | 鏡頭縮圖的加密密碼；沒設就完全不存影像，只存數值特徵 |
   | `METEOBLUE_API_KEY` | Secret | meteoblue 背景成員（選填） |

3. 外部觸發見上一節。

## Workflows

| workflow | 觸發 | 做什麼 |
|---|---|---|
| `hourly.yml` | 每小時十二次、擷取工作補啟動、手動、外部觸發 | guard → 取回狀態 → 地形屬性（需要時）→ 抓模式資料 → 計分 → 標註 →（額度放得下一整天時）回溯最多 2 天 → 驗證 → 每晚 03:00 起的第一輪加跑「回溯與學習」→ 存狀態 → 需要時派發擷取 → 建網頁、部署 |
| `capture.yml` | `hourly` 派發 | 事件窗內依間隔擷取已核准鏡頭的快照特徵，上傳到 Release `skyglow-inbox`；整點過 5 分沒有 hourly 就補啟動 |
| `discover.yml` | 每天 12:07、手動 | 找每個地點 3 km 內（最遠放寬到 10 km）的公路局鏡頭，每支抓一張判斷有沒有天空，列在判讀與資料頁供核准 |
| `backfill.yml` | 手動（Actions → backfill → Run workflow） | 立刻跑一次每晚的「回溯與學習」（見下節），範圍與天數可改 |
| `intake.yml` | 標題以 `[skyglow]` 開頭的 issue（只接受 repo 擁有者） | 抽查結果（寫回後立刻更新網頁，送出的項目不再列出）、鏡頭核准與移除 |
| `test.yml` | push、手動 | 離線測試 |

狀態（SQLite 資料庫、近兩天模式原始回應、地點屬性）存在 Release `skyglow-state`，每次只留最新兩份與每日備份。

## 執行報告

每個 workflow 每跑一次都寫一份報告（`skyglow.runreport`），也包括失敗的、被 guard 略過的那一輪。報告固定分四段：

- **本輪目標**：這一輪要做的事，例如「為 96 個攝影點更新預報」「擷取 6 支鏡頭在 4 個事件窗的畫面」「處理 Issue #9」。
- **成功與失敗**：每個目標或事件的結果（成功、失敗、略過），附數量或錯誤訊息；workflow 自己的步驟有失敗也列在這裡。
- **消耗的額度**：本輪的 Open-Meteo 加權呼叫（分即時預報、回溯、其他）、氣象署與 meteoblue 呼叫次數、公路局影像張數、GitHub API 次數（程式自己發出的請求，逐次記下；workflow 檔裡的 `gh` 指令沒有算進來）、Actions 執行時間。
- **預計剩下的額度**：Open-Meteo 過去 24 小時與這一小時還剩多少（本專案上限 8,000／4,000、免費版 10,000／5,000），以及照過去 24 小時的用量推估「未來 24 小時用掉多少、還剩多少」；GitHub API 這一小時剩多少；公開 repo 的標準 runner 不計費。

報告在三個地方：Actions 該次執行的 Summary（完整版）、Release `skyglow-state` 的 `report-<workflow>.json`（各留最近 20 次）、判讀與資料頁的「執行報告」（各 workflow 最近一次，由每小時預報建網頁時收集）。沒有資料庫的工作（擷取、找鏡頭、Issue、測試）不呼叫 Open-Meteo，它們的「剩下的額度」取自最後一次每小時預報或回溯寫的 `quota.json`，並註明是幾點的快照。

## 回溯與學習（每晚，或 backfill.yml 立刻跑）

同一段程式（`python -m skyglow.run_nightly`）：每小時預報在 03:00–06:00 之間的第一輪順便跑（超過 30 小時沒跑過則任何時間都跑），`backfill.yml` 按下去就立刻跑。回溯本身（`backfill.run`）另外在每小時預報裡、額度放得下下一整天時補最多 2 天，所以前一晚的用量一滿 24 小時釋出就接著補，不必等到隔晚。

1. **只補缺的**：逐天、逐個地點檢查資料庫裡有沒有那天的預報（回推或即時都算），有就跳過，沒有的才向 Open-Meteo 要當時已發布的模式預報，從最近的日子往回補；同一天後來新增的地點單獨補。抓失敗或存檔缺那一輪的日子，6 小時後再試，最多三次。
2. **範圍**：過去 90 天（`hindcast.default_days`，最遠到 Open-Meteo 歷史存檔的起點 2026-04-02），有機場可比對的日出、日落地點（目前 47 個）。雲海、琉璃光多數只配到自動站，過去的實況拿不到，所以不回溯。
3. **額度**：只用即時預報用剩的部分（每天 8,000 減去即時預報過去 24 小時用量的 1.2 倍，至少保留 3,500；每小時另留 600），整天放得下才開始那一天，用完就停，下一晚接著補。補一天約 440 次加權呼叫。
4. **學習**：替補回的事件窗抓機場報文標註，接著學鏡頭判讀器、模式權重（成員比最好的成員差，且差距的 95% 區間不含 0，才依區間下限調降；區間以「整天」重抽樣，至少 10 天）、物理參數，檢查各景觀的機率校準門檻，重算驗證指標，清理過期資料。
5. **報告**：執行報告列出每個補回的日子（地點、事件窗、預報、加權呼叫）、整天已有而跳過的天數、還缺幾天與共需多少（逐天依要抓的點數計算，和開始補之前的檢查同一套算法）、下一天最早幾點能補（依舊用量滿 24 小時釋出的時間推算）、模式權重前後；判讀與資料頁的狀態有一行最近一次的回溯摘要。

## Open-Meteo 額度

免費版上限是每分鐘 600、每小時 5,000、每天 10,000 次加權呼叫；程式自己再壓在每分鐘 500、每小時 4,000、每天 8,000。加權方式：點數 × max(1, 變數數 × 模式數 / 10)。

- 96 個地點對到 0.05° 的格點後是 75 個請求點，其中 35 點（雲海、琉璃光與 300 m 以上的地點）要整個垂直剖面。
- 每個模式有新的一輪（約每 6 小時）才重抓，光路三個模式一次請求、最多 6 小時抓一次，氣溶膠 12 小時一次。
- 2026-11-28 21:51 第一次正式執行的實際加權：剖面點 IFS 108.5、GFS 164.5、ICON 164.5；地面點各 44；光路 300（250 點）；氣溶膠 75。照每天 4 輪推算，即時預報一天約 3,800（推算值）。
- 歷史重播只算自己的用量：「8,000 −（即時預報過去 24 小時用量 × 1.2，至少 3,500）」；一天的重播（約 440）放得下才開始，不會抓一半。

## 鏡頭

設定檔（`config/cameras.yaml`）啟用 6 支公路局鏡頭，2026-11-28 下午在瀏覽器看過畫面：八里左岸 2 支、淡水漁人碼頭 1 支（日落）、合歡山武嶺 2 支（雲海）、合歡山昆陽 1 支（雲海、琉璃光）。2026-11-28 23:39 由 issue #1 另外核准（`config/cameras_approved.json`）：台東三仙台 2 支（日出、日落）、八里左岸再 2 支（淡江大橋橋面、台 61 線 1K+305）、合歡山武嶺再 1 支（水晶宮旁）；和設定檔同一支、同一地點的核准只合併用途，不會重複擷取。2026-11-29 07:35 再逐支看過 45 支候選的白天畫面，加入 10 支：日落 6 支（永安漁港、竹圍漁港、後龍好望角、通霄、王功、芳苑，都在西部濱海公路上、天空占三到五成）、朝燒 2 支（外澳、多良車站，天空偏少，存疑）、雲海 2 支（隙頂、頂石棹）。合計 21 支、15 個地點；鏡頭朝向是從畫面推斷，資料裡沒有。公路局鏡頭停機時會回一張 1024×1024 的替代圖（扳手或紅叉），程式把它當成擷取失敗（那 45 支裡有 8 支是替代圖，舊的搜尋把它們誤判成「天空很多」）。原本的 `wuling_pavilion`（武嶺亭）畫面多半是停車場，已停用。其他地點的候選由 `discover` 每天中午找，在判讀與資料頁勾選後開 issue 核准。自動擷取只用公路局快照；YouTube 直播依其服務條款不擷取，設定檔裡 `capture: none` 的直播只列在網頁各攝影點的「即時影像」連結。

影像隱私：原始影像任何地方都不存。設了 `SKYGLOW_VIEW_KEY` 時，每支鏡頭每個事件窗只留第一張、最亮、最後一張縮圖，以 AES-256-GCM 加密（金鑰由密碼經 PBKDF2-SHA256 60 萬次導出），網頁在瀏覽器內解密；加密檔是公開的，密碼強度就是全部的保護。

## 人工回報

`labels/reports.csv`（UTF-8），`site_id` 用 `config/spots.csv` 的座標代號（判讀與資料頁的地點清單可查）：

```csv
site_id,phenomenon,date,hour,grade,peak_time,positive_only,annotator,note
s25160_121433,FIRE_SS,2026-11-18,,2,17:14,0,rosh,西側中雲整片轉紅
s25177_121521,SEA,2026-11-19,6,0,,0,rosh,在霧中看不到雲海
```

`grade`：0 沒發生、1 弱、2 明顯、3 強（0 也要回報，沒有負例就無法校準）；雲海、琉璃光要填 `hour`。

### 網頁抽查

判讀與資料頁的「抽查」列出近 7 天判讀器最沒把握的時段（最多 12 個）。按「送出這一輪的抽查」會開一張預先填好的 GitHub issue，**這一輪的每個項目都會送出**，選「看不出來」的 `grade` 留空。

- 網頁一確認 GitHub 上有這張 issue（repo 擁有者開的、標題 `[skyglow] review`），就把裡面的項目從清單移除，這一輪結束；之後每次打開頁面也會先查最近 50 張 issue，已送出的不再列出。查詢走 GitHub 公開 API，每個 IP 每小時 60 次。
- intake workflow 把每一列寫進 `labels/reports.csv`（看不出來的 `grade` 留空，只記為看過、不當標註；讀不懂的列回報在 issue 裡），之後建網頁時不再列出；接著立刻跑一次每小時預報更新網頁。
- 已不在地點清單裡的地點（例如舊的 `wuling`）不會再出現在抽查清單：2026-11-30 以前它每次送出都被 intake 拒絕、又一直留在清單上。

## 本機執行與測試

```bash
pip install -r requirements.txt -r requirements-dev.txt
export SKYGLOW_HOME=$PWD/.skyglow PYTHONPATH=src
python -m skyglow.run_hourly          # 一次完整的每小時流程
python -m skyglow.publish             # 建網頁到 $SKYGLOW_HOME/site_build
python -m pytest -q                   # 離線測試
```

測試只用 2026-11-28 在 GitHub runner 上錄下的真實回應（`tests/data/recorded`，清單與查詢見 `tests/data/README.md`）；錄不到的請求一律當成連線失敗。

## 已知限制

- **分數還沒有校準成機率**：目前公開的是 0–100 的指數。累積足夠的實況標註（機場報文、測站、鏡頭、人工回報）後，才會在回測證明有改善時換成機率。2026-11-28 舊版 5 個點的回測：68 個事件窗、AUC 0.86（0.76–0.94），樣本仍少。
- **機場報文只能間接判斷火燒雲**：METAR 描述的是機場上空的雲層，不是攝影點看出去的方向；東部花蓮一帶 60 km 內沒有 IEM 有存檔的機場，那些點沒有自動標註。
- **雲海判斷依賴模式的垂直解析度**：IFS 在 975/950/900/800 hPa 沒有資料，GFS、ICON 有；低層雲頂的高度誤差直接影響雲海分數。
- **地形屬性的解析度**：地平線用 zoom 10（約 140 m 一格），近處小地物（樹、建物）不在其中。試算表裡有幾個點的地形高度和地名不太相符（例如「外澳沙灘（宜蘭）」108 m、「多良車站」−0.9 m），可能是座標位置的問題，值得核對。
- **城市燈光是 2016 年的年合成**，之後的光害變化沒有反映。
- **GitHub 排程沒有服務保證**：沒有外部觸發時，白天沒有擷取工作的時段可能整段漏跑；設了外部觸發後只剩外部服務與 GitHub 同時出問題的情況。判讀與資料頁會顯示漏掉的鐘點。
- **鏡頭方向無法自動確認**：discover 只能判斷畫面上方有沒有天空，朝向要人看過才知道。

## 資料來源與授權標示

- 天氣模式：Open-Meteo（CC BY 4.0），資料來自 ECMWF、NOAA、DWD；氣溶膠：Copernicus Atmosphere Monitoring Service。
- 地形：AWS Terrain Tiles（AWS Open Data，原由 Mapzen 製作；來源含 SRTM、ETOPO1 等，各來源的標示要求見 <https://github.com/tilezen/joerd/blob/master/docs/attribution.md>）。
- 城市燈光：NASA GIBS，VIIRS Black Marble。
- 交通部中央氣象署：WRF、測站觀測與歷史，政府資料開放授權條款第 1 版。
- 交通部公路局：省道 CCTV，政府資料開放授權條款第 1 版。原始影像不公開。
- 機場報文：Iowa Environmental Mesonet（Iowa State University）。
- meteoblue（有金鑰時）：頁尾標示「Weather data by meteoblue」並連回原站。
- 太陽與月亮位置：astral 套件；色彩度公式：Hasler & Süsstrunk (2003)。
