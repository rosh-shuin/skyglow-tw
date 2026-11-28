# skyglow-tw：火燒雲・雲海・琉璃光 每小時 24 小時預測

每小時第 17 分（台北時間）由 GitHub Actions 的雲端 runner（`ubuntu-latest`）執行：從 Release 資產取回上一小時的資料庫 → 檢查資料來源（preflight）→ 抓 Open-Meteo 三個全球模式（ECMWF IFS 0.25°、NOAA GFS、DWD ICON）與 CAMS 氣溶膠 → 建立未來 24 小時的事件窗 → 每個模式各算一次物理分數 → 合成指數、峰值時刻與信心 → 把當下用到的特徵原封存檔 → 有標註就以「有沒有發生」回測並學習 → 存回資料庫 → 輸出網頁並部署到同一個 repo 的 GitHub Pages。氣象署 WRF 3 km、氣象署測站與鄉鎮預報、meteoblue 雲量都以**背景資料**接進來：每小時照算、照存，但要等回測證明加進去會讓分數變好，才會影響公開的預測（見〈背景資料〉）。

網頁分成兩頁：**預報頁**（`index.html`：24 小時天色色票、最值得去的時段、各觀測點細節、近 30 天預報與實際觀測、準不準）與**判讀與資料頁**（`ops.html`：系統狀態、實際觀測標註、準確度細節、模型與校準、背景資料、鏡頭、抽查）。兩頁的每個數字都來自 `data/*.json`，由每小時的 job 從資料庫算出，頁面裡沒有寫死的示範數字。

「有沒有發生」除了人工回報與鏡頭判讀，也用公開的**實際觀測**判斷條件有沒有出現：日出日落用附近機場的 METAR，雲海與琉璃光用氣象署上下兩個測站（見〈實際觀測標註〉）。新版第一次執行就回填過去 60 天的機場觀測，所以準確度、背景成員比較、基準比較從第一天就有實際數字。

影像判讀器的抽查、鏡頭的尋找與核准、背景資料的狀態都在網頁上操作；網頁是靜態的，按鈕會開一個 GitHub issue，由 `intake` workflow 寫回 repo（只接受 repo 擁有者開的 issue）。道路鏡頭的影像**不公開**：沒有設定 `SKYGLOW_VIEW_KEY` 時任何地方都不存影像，只存數值特徵；設定後只存加密縮圖，在你的瀏覽器裡輸入密碼才解得開（見〈影像保存與隱私〉）。

第一次上線就用真實資料：正式程式路徑只有真的 HTTP 連線，沒有任何切換成假資料的開關；上線前跑 `probe`（各資料來源在 GitHub runner 上連不連得到）與 `bootstrap`（preflight → 用 Open-Meteo Single Runs API 把過去幾十天「當時已發布的模式預報」重播一遍），讓驗證與基準比較第一天就有東西可看（前提是那些日子有標註，見〈回測：有沒有發生〉）。

## 目前做到哪裡

| 項目 | 狀態 | 說明 |
|---|---|---|
| 事件窗：日落、朝燒、雲海（20–12 時逐時）、琉璃光（航海暮光後逐時） | 已實作 | `windows.py` |
| 上線前與每 24 小時的資料來源檢查：哪些模式可用、各模式有哪些等壓面、CAMS、meteoblue、Single Runs | 已實作 | `preflight.py`；模式被拒（HTTP 400）時自動重檢並改用可用的模式 |
| Open-Meteo 多模式、等壓面剖面、CAMS AOD／PM2.5、加權額度控管、有新 run 才提前重抓 | 已實作 | `ingest/openmeteo.py` |
| meteoblue `clouds-3h` 雲量當火燒雲成員（需金鑰，每日呼叫上限） | 已實作；背景成員，回測證明有幫助才納入 | `ingest/meteoblue.py`、`models/physics.py` |
| meteoblue 頁面連結、meteoblue Image API 與 meteograms.com 氣象圖當人工對照 | 已實作；圖片預設關閉 | `ingest/references.py`、網頁「對照其他預報」 |
| 沿太陽方位 25–400 km 光路取樣（每個事件窗依當天方位） | 已實作 | `geo/lightpath.py` |
| 火燒雲五成分、雲海四成分、琉璃光四成分物理分數 | 已實作 | `features/` |
| as-issued 特徵快照、預測（區分即時／歷史重播）、標註、驗證、模型登錄（SQLite） | 已實作 | `db.py` |
| 歷史重播：Single Runs API，只用發布時刻前 8 小時已存在的 run | 已實作 | `backfill.py`、`bootstrap.yml` |
| 人工回報匯入（`labels/reports.csv`）、照片 EXIF 匯入（只有正例） | 已實作 | `label/reports.py`、`import_photos.py` |
| 公路局即時影像：自動找出地點附近的鏡頭、一次核准、只在事件窗內擷取 | 已實作；武嶺亭鏡頭預設啟用 | `cameras.py`、`ingest/cctv.py`、`ingest/frames.py` |
| 影像判讀（火燒雲、雲海、琉璃光）：每支鏡頭自己的基準、規則起步、人工抽查後各鏡頭自行學習 | 已實作，待人工抽查 | `label/judges.py`、`label/review_sheet.py` |
| 機率式驗證：Brier、BSS、log loss、ROC-AUC、PR-AUC、ECE、可靠度、峰值誤差 | 已實作 | `verify/` |
| 事件式驗證：門檻掃描（命中率、誤報率、CSI、ETS、HSS、PSS）、相對經濟價值、Murphy 分解、峰值 ±10 分命中率、強事件、只有正例的百分位、基準比較 | 已實作 | `verify/events.py`、`verify/backtest.py` |
| 邏輯迴歸校準、挑戰者／冠軍、bootstrap、線上更新、自動回退 | 已實作，待標註 | `verify/backtest.py`、`models/calibrate.py` |
| Δ（峰值俯角偏移）與模式權重學習、PSI 漂移、主動學習清單 | 已實作，待標註 | `models/physics.py`、`verify/backtest.py` |
| 雲端執行：每小時預測、事件窗前才啟動的擷取 job、每晚學習併入每小時 job | 已實作；`probe` 已在 GitHub 上跑過，其餘 workflow 尚未完整跑過 | `.github/workflows/` |
| 狀態保存：資料庫與近 2 天原始回應打包成 Release 資產，下一小時取回 | 已實作 | `state.py` |
| 網頁操作：判讀器抽查、找鏡頭、核准／移除鏡頭（開 issue → `intake` 寫回 repo） | 已實作 | `site/ops.js`、`intake.py` |
| 影像只存加密縮圖（AES-256-GCM，瀏覽器內解密）；沒有密碼就完全不存影像 | 已實作 | `crypto.py`、`ingest/frames.py` |
| API 金鑰遮蔽：錯誤訊息、資料庫副本、網頁檔案上線前檢查 | 已實作 | `redact.py` |
| 氣象署 WRF 3 km（雲量、濕度剖面、光路格點）當背景模式成員 | 已實作；變數清單未用真檔確認 | `ingest/cwa.py` |
| 氣象署自動站觀測、鄉鎮預報當校準的背景特徵 | 已實作；JSON 結構未用真金鑰確認 | `ingest/cwa.py`、`features/background.py` |
| 實際觀測標註：機場 METAR（日出日落）、氣象署上下兩站（雲海、琉璃光）、署屬有人站 30 天逐時歷史（C-B0024-001） | METAR 已用 2026-11-28 從 IEM 抓的真實報文驗證（見下方「第一次實測」）；C-B0024-001 要金鑰，取得網址與巢狀結構要在 GitHub 上第一次執行時確認（判讀與資料頁會顯示結果或錯誤） | `ingest/metar.py`、`label/conditions.py`、`ingest/cwa.py` |
| 指數分級比對（指數 ≥60／30–60／<30 時條件出現的比例、AUC）、背景特徵直接比對、校準樣本進度 | 已實作 | `verify/backtest.py` |
| 網頁：預報頁（扁平色票風）與判讀與資料頁分開 | 已實作 | `site/index.html`、`site/app.js`、`site/ops.html`、`site/ops.js`、`site/style.css` |
| 鏡頭：每天 12:07 自動搜尋觀測點附近的公路局鏡頭、實際抓一張測試，列成清單勾選核准 | 已實作 | `discover.yml`、`cameras.py`、判讀與資料頁「鏡頭」 |
| 鏡頭：人工逐支打開畫面檢查過的候選清單（公路局 13 支、官方 YouTube 直播 6 支），在判讀與資料頁勾選核准 | 已實作；2026-11-28 檢查 | `config/camera_shortlist.yaml` |
| Himawari、探空即時修正與成分驗證 | 未實作（階段 2） | — |
| 衛星判讀雲海（Himawari）、DEM 地平線、VIIRS 燈光指數、LightGBM | 未實作（階段 2–3） | 目前燈光指數與地平線仰角是設定檔裡的假設值 |

## 雲端部署（GitHub Actions）

### 一次性設定

1. 建立**公開** repo（例如 `skyglow-tw`），放這份程式碼。公開的理由是費用：標準 GitHub 雲端 runner 在公開 repo 免費（[GitHub Actions 計費](https://docs.github.com/en/billing/concepts/product-billing/github-actions)）；私有 repo 每月有額度上限，本系統每小時一次、加上事件窗前的擷取 job，會用掉不少。**公開代表程式碼、workflow 紀錄、Release 資產、網頁都是任何人看得到的**，見下方〈公開的東西〉。
2. Settings → Pages → Build and deployment → Source 選 **GitHub Actions**。
3. Settings → Secrets and variables → Actions：

   | 名稱 | 種類 | 必要 | 用途 |
   |---|---|---|---|
   | `SKYGLOW_VIEW_KEY` | Secret | 選填，**要看縮圖就必填** | 縮圖加密密碼。沒設：任何地方都不存影像，只存數值特徵，網頁抽查只看得到判讀結果。至少 8 個字元；建議 4 個以上隨機單字或 20 個字元以上，因為加密檔是公開的，密碼強度就是唯一的保護 |
   | `CWA_API_KEY` | Secret | 選填 | 氣象資料開放平臺的授權碼：測站觀測與鄉鎮預報（WRF 不需要） |
   | `METEOBLUE_API_KEY` | Secret | 選填 | meteoblue 雲量背景成員與對照圖 |
   | `METEOGRAMS_TOKEN`、`METEOGRAMS_URL_TEMPLATE` | Secret、Variable | 選填 | meteograms.com 對照圖（見〈資料來源〉） |
   | `SKYGLOW_RUNNER` | Variable | 選填 | 預設 `ubuntu-latest` |
   | `SKYGLOW_CAPTURE_RUNNER` | Variable | 選填 | 只有擷取 job 改用這個 runner。如果 `probe` 顯示公路局擋 GitHub 的 IP，可設成 `self-hosted`，只讓擷取在自己的電腦跑 |

4. Workflow permissions 不用改：每個 workflow 都自己宣告需要的權限（`permissions:`）。如果 `intake` 推送時出現 403，再到 Settings → Actions → General 把 Workflow permissions 改成 Read and write。
5. Actions → **probe** → Run workflow：在 GitHub runner 上實際連一次 Open-Meteo、公路局鏡頭清單與快照、氣象署 WRF（S3）、氣象署 API，結果寫在該次執行的 Summary。公路局那兩列失敗，就是 runner 的 IP 連不到，請改用 `SKYGLOW_CAPTURE_RUNNER`。
6. Actions → **bootstrap** → Run workflow：preflight 失敗就停下；成功則先跑第一次預測，再用剩下的 Open-Meteo 額度重播過去 30 天（見〈API 額度〉），最後存檔。一小時內重播不完的日子，之後每晚自動補。之後每小時自動執行。網頁網址是 `https://<帳號>.github.io/<repo>/`。

### 每小時的 job

`hourly.yml`，每小時第 17 分（`timezone: Asia/Taipei`）：

1. `state pull`：從 Release `skyglow-state` 取回最新的 `state-*.tar.gz`（資料庫＋近 2 天模式原始回應＋鏡頭清單快取），再把 Release `skyglow-inbox` 裡擷取 job 上傳的影像特徵併進資料庫，併完就刪。
2. `run_hourly`：預測、標註、驗證（見〈執行流程〉）。
3. `run_nightly --if-due`：台北時間 03:00–06:00 之間、當天 03:00 以後還沒跑過才跑；超過 30 小時沒跑也會跑。排程被延遲或漏掉一小時，不會因此少學一天。
4. `state push`：上傳新的狀態檔，只留最新兩份；每天第一次另存 `backup-YYYYMMDD.tar.gz`（保留份數見 `scoring.yaml` 的 `backups_keep`）。
5. 排程是 `schedule` 觸發、且 repo 最後一個 commit 超過 45 天時，推一個空 commit（見下方 60 天規則）。
6. 接下來 70 分鐘內有事件窗要擷取，就派發 `capture.yml`（附結束時刻）。
7. 建網頁，交給 `deploy` job 部署到 Pages。

| workflow | 觸發 | 做什麼 |
|---|---|---|
| `hourly.yml` | 每小時 :17、手動 | 上面七步 |
| `capture.yml` | `hourly` 派發 | 依各鏡頭間隔擷取到事件窗結束；每 15 分鐘把特徵（有密碼時加上加密縮圖）上傳到 `skyglow-inbox` |
| `intake.yml` | 開 issue，標題以 `[skyglow]` 開頭，**只接受 repo 擁有者** | 抽查結果寫進 `labels/reports.csv`、鏡頭核准／移除寫進 `config/cameras_approved.json`（commit），或派發 `discover`；完成後留言並關閉 issue |
| `discover.yml` | 每天 12:07（`timezone: Asia/Taipei`）、`intake` 派發、手動；`hourly` 在白天發現還沒有候選清單時也會派發一次 | 找各觀測點方圓 15 km 的公路局鏡頭（不到 3 支就列最近的 3 支，最遠 40 km），每支實際抓一張判斷畫面與天空，候選清單上傳成 Release 資產，接著派發 `hourly` 讓清單出現在判讀與資料頁 |
| `probe.yml` | 手動 | 資料來源連線測試 |
| `nightly.yml` | 手動 | 立刻跑一次每晚學習並備份（平常已併在每小時 job 裡） |
| `bootstrap.yml` | 手動 | 上線前檢查 → 第一次預測 → 歷史重播 |
| `test.yml` | push、手動 | 離線測試；檔案缺漏或壞掉會在 push 後幾分鐘內顯示，不必等到下一次每小時執行 |

`hourly`、`nightly`、`bootstrap` 共用 concurrency group `skyglow-state`，不會同時改資料庫；擷取 job 不碰資料庫，只上傳檔案。

### 公開的東西

| 東西 | 誰看得到 | 內容 |
|---|---|---|
| 網頁（Pages） | 任何人 | 預測、驗證指標、抽查清單、背景資料狀態；縮圖是加密檔 |
| Release 資產 | 任何人 | 資料庫（預測、特徵、標註、加密縮圖、錯誤紀錄）、近 2 天模式原始回應、鏡頭候選清單 |
| workflow 紀錄 | 任何人 | 執行輸出。GitHub 只遮蔽 Secrets 在**紀錄**裡出現的值（[說明](https://help.github.com/en/actions/concepts/security/about-secrets)） |
| issue | 任何人 | 抽查結果與鏡頭核准的 CSV |

資料庫與網頁不在 GitHub 的遮蔽範圍內，所以程式自己處理：`redact.py` 把錯誤訊息裡的 `Authorization=`、`apikey=` 等參數與所有 Secret 的值換成 `***`（requests／urllib3 連線失敗的錯誤訊息會帶完整網址，包含查詢字串）；打包狀態檔時再掃一次資料庫副本的每個文字欄位、`VACUUM` 後檢查整個檔案，還找得到就**拒絕上傳**；建網頁時最後掃一次所有檔案。

### 雲端的限制（已查證）

- 排程不保證準時：GitHub 文件寫明負載高時排程會延遲，每小時整點是高負載時段，負載夠高時排隊中的 job 可能被丟掉；最短間隔 5 分鐘（[events that trigger workflows](https://docs.github.com/en/actions/using-workflows/events-that-trigger-workflows#schedule)）。所以排在 :17，每晚學習用 `--if-due` 補。
- 雲端 runner 每個 job 最多 6 小時（[GITHUB_TOKEN 文件](https://docs.github.com/en/actions/concepts/security/github_token)）。擷取 job 設 100 分鐘上限，每小時 job 90 分鐘。
- 用 `GITHUB_TOKEN` 觸發的事件不會產生新的 workflow，但 `workflow_dispatch` 例外（[說明](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)）；擷取與 discover 都靠這個例外派發。
- 公開 repo 60 天沒有活動，排程會被自動停用（[GitHub 文件](https://docs.github.com/en/enterprise-server@3.7/actions/learn-github-actions/usage-limits-billing-and-administration)）。本系統的狀態存在 Release、平常不 commit，所以每小時 job 會在 45 天沒 commit 時推一個空 commit。**未查證**：bot 推的空 commit 是否算「活動」。若排程仍被停用，到 Actions 分頁按 Enable workflow。
- 一個 Release 最多 1,000 個資產、每個檔案小於 2 GiB（[About releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)）。狀態檔只留兩份加備份、擷取的檔案併完就刪。
- GitHub 附加產品條款：使用雲端 runner 時，不得用於「與該 repo 軟體專案的製作、測試、部署或發布無關」的活動（[條款](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features)）。**推論**：每小時 job 是在建置並發布這個專案的網頁，屬於發布；擷取 job 是長時間抓外部影像，條款沒有直接說它算不算，屬灰色地帶。在意的話把 `SKYGLOW_CAPTURE_RUNNER` 設成自己的電腦。

## 本機執行（開發與除錯）

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
export PYTHONPATH=src SKYGLOW_HOME=$PWD/var        # 不設 SKYGLOW_HOME 時就是 ./var
# 選填：export CWA_API_KEY=... METEOBLUE_API_KEY=... SKYGLOW_VIEW_KEY=...

python -m skyglow.probe                # 各資料來源連不連得到
python -m skyglow.preflight            # 實際呼叫各 API；沒有任何模式可用時 exit 1
python -m skyglow.backfill --days 30   # 重播昨天往前 30 天，額度用完會停，下次接著補
python -m skyglow.run_hourly           # 一次即時預測
python -m skyglow.run_nightly          # 一次每晚學習
python -m skyglow.publish              # 建網頁到 $SKYGLOW_HOME/site_build
```

沒有 `GITHUB_REPOSITORY`／`GITHUB_TOKEN` 時，`python -m skyglow.state` 什麼都不做，資料只留在本機。Windows PowerShell 把 `export` 換成 `$env:NAME = "..."`。

1. **preflight** 用第一個啟用地點做一次小查詢，寫出 `preflight.json`：每個模式的低／中／高雲是否有資料（48 小時內最長缺口 ≤ 3 小時、涵蓋 ≥ 24 小時）、哪些等壓面同時有 RH 與重力位高度、CAMS 是否回應、meteoblue 金鑰是否可用、Single Runs API 接不接受日期範圍。之後每小時的管線只用 preflight 判定可用的模式；某個模式突然回 HTTP 400（例如 ICON 規則網格停產），會立刻重跑 preflight、改用剩下的模式重抓，並在網頁的系統訊息寫明。
2. **backfill** 對每一天模擬「09:17 發布」：只取 UTC 0／6／12／18 時、且在發布前 8 小時以前就已初始化的那一個 run，用 Single Runs API 抓整個 run 的地點剖面與光路雲量，算出的預測標成 `origin='hindcast'`、機率欄留空（只有指數）。已經有即時預測的日子會跳過，重跑也不會重複。氣象署 WRF 與 meteoblue 沒有歷史 run 可重播，背景成員只從上線那天開始累積。
3. `SKYGLOW_NOW` 只給測試用。Forecast API 永遠回傳最新預報，把「現在」設到過去會讓資料與時間對不上；要重算過去的日子請用 backfill。
4. 測試用的合成資料在 `tests/synthetic.py`，只由 `tests/conftest.py` 注入；`src/` 底下的 `make_transport()` 永遠回傳真正的 HTTP 連線。

## 目錄樹

```text
skyglow-tw/
├─ .github/workflows/
│  ├─ hourly.yml           每小時第 17 分（Asia/Taipei）：取回狀態、預測、（到時間就）每晚學習、存回、派發擷取、建網頁、部署
│  ├─ capture.yml          由 hourly 派發：事件窗內擷取，特徵與加密縮圖上傳到 skyglow-inbox
│  ├─ intake.yml           網頁開的 issue（只限擁有者）：抽查結果、核准／移除鏡頭、找鏡頭
│  ├─ discover.yml         找地點附近的公路局鏡頭，產生候選清單
│  ├─ probe.yml            手動：各資料來源在 GitHub runner 上連不連得到
│  ├─ nightly.yml          手動：立刻跑一次每晚學習並備份
│  ├─ bootstrap.yml        手動：上線前檢查 → 第一次預測 → 歷史重播
│  └─ test.yml             push 時跑離線測試
├─ config/
│  ├─ sites.yaml           地點：座標與海拔附來源；視野方位、地平線、燈光指數為假設值
│  ├─ models.yaml          API 端點、模式、變數、等壓面、更新頻率、額度、preflight、hindcast、meteoblue、氣象署、狀態檔、對照圖
│  ├─ scoring.yaml         所有門檻與權重（初始假設，見下文）
│  ├─ cameras.yaml         影像來源、擷取間隔、預設鏡頭
│  └─ cameras_approved.json  網頁核准的鏡頭（由 intake 寫入；第一次核准時才出現）
├─ labels/
│  └─ reports.csv          人工回報（網頁抽查也寫到這裡）
├─ site/                   公開網頁：預報頁（index.html、app.js）、判讀與資料頁（ops.html、ops.js）、共用 style.css
├─ src/skyglow/
│  ├─ settings.py          讀設定、地點資料類別
│  ├─ db.py                SQLite 綱要、欄位遷移與工具
│  ├─ timeutil.py          台北時間與 UTC 轉換
│  ├─ mathutil.py          內插（可跨 ≤ 3 小時缺值）、S 形函數、球面大圓計算
│  ├─ windows.py           四種事件窗
│  ├─ preflight.py         資料來源實測（python -m skyglow.preflight）
│  ├─ probe.py             雲端 runner 連線測試（python -m skyglow.probe）
│  ├─ backfill.py          歷史重播（python -m skyglow.backfill）
│  ├─ import_photos.py     照片 EXIF 轉候選標註（python -m skyglow.import_photos）
│  ├─ cameras.py           鏡頭登錄：discover／approve／list／remove／refresh（python -m skyglow.cameras）
│  ├─ state.py             狀態檔打包、上傳、取回（GitHub Release 資產；python -m skyglow.state）
│  ├─ intake.py            解析網頁開的 issue，寫入 reports.csv 或 cameras_approved.json
│  ├─ crypto.py            縮圖加密（PBKDF2-SHA256 60 萬次 → AES-256-GCM）
│  ├─ redact.py            API 金鑰遮蔽
│  ├─ ingest/
│  │  ├─ transport.py      HTTP（重試、429、Retry-After）
│  │  ├─ openmeteo.py      參數、加權計次、分批、解析、run 時間、原始回應存檔
│  │  ├─ meteoblue.py      meteoblue packages API 參數與解析、頁面連結
│  │  ├─ cwa.py            氣象署 WRF（GRIB2，eccodes）、測站觀測、鄉鎮預報、有人站 30 天逐時歷史
│  │  ├─ metar.py          機場 METAR：IEM 存檔與 AWC 備援、報文解析、依觀測點高度分雲層
│  │  ├─ references.py     meteoblue／meteograms 對照圖下載
│  │  ├─ cctv.py           公路局鏡頭清單解析、距離篩選、快照與 MJPEG 第一幀
│  │  ├─ frames.py         擷取計畫、事件窗內擷取（本機寫資料庫，雲端寫成上傳檔）
│  │  └─ inbox.py          把擷取 job 上傳的檔案併進資料庫（去重、保留首／最亮／末三張縮圖）
│  ├─ geo/
│  │  ├─ sun.py            日出日落、方位、俯角反推時刻、θmax、光線高度、月亮
│  │  └─ lightpath.py      沿方位取樣點與格點對齊
│  ├─ features/
│  │  ├─ profile.py        等壓面剖面、飽和層上下界
│  │  ├─ fire.py           火燒雲五成分
│  │  ├─ sea.py            雲海四成分
│  │  ├─ glaze.py          琉璃光四成分
│  │  └─ background.py     校準用背景特徵：鄉鎮預報降雨機率與天氣描述、測站濕度
│  ├─ models/
│  │  ├─ physics.py        多模式合成（背景成員只算不併）、信心、峰值區間；Δ、模式權重與背景成員評估
│  │  ├─ calibrate.py      邏輯迴歸（IRLS＋ridge）、SGD、滾動樣本外預測
│  │  └─ registry.py       冠軍／挑戰者／退役版本
│  ├─ label/
│  │  ├─ reports.py        匯入 reports.csv
│  │  ├─ conditions.py     實際觀測標註：METAR（日出日落）、上下兩站（雲海、琉璃光）
│  │  ├─ fire_color.py     Hasler–Süsstrunk 色彩度與暖色像素比例（火燒雲）
│  │  ├─ image_features.py 天空區與地面區的亮度、對比、飽和度、白色比例、邊緣密度
│  │  ├─ judges.py         每支鏡頭的基準、規則判讀、學習型判讀（交叉驗證）
│  │  └─ review_sheet.py   本機抽查頁（雲端改用網頁）
│  ├─ verify/
│  │  ├─ metrics.py        Brier、AUC、AP、ECE、可靠度、PSI、bootstrap
│  │  ├─ events.py         列聯表分數、門檻掃描、經濟價值、Murphy 分解、峰值命中、百分位
│  │  └─ backtest.py       驗證資料集、滾動指標、基準比較、背景特徵挑戰者、升級、回退、線上更新、漂移、待確認清單
│  ├─ pipeline.py          每小時與每晚步驟
│  ├─ runner.py            run_log 與心跳
│  ├─ maintenance.py       清理與備份
│  ├─ publish.py           輸出 JSON、抽查清單與加密縮圖、建網頁（最後檢查有沒有金鑰）
│  ├─ run_hourly.py
│  ├─ run_nightly.py       --if-due：每天一次，給每小時 job 呼叫
│  └─ capture.py           擷取入口：--check 看要不要派發、--until 擷取到事件窗結束
├─ tests/                  118 個離線測試；synthetic.py 是只給測試用的假 API
├─ pyproject.toml
├─ requirements.txt
└─ requirements-dev.txt

$SKYGLOW_HOME              資料夾（雲端是 runner 的暫存區，每小時從 Release 取回；本機預設 ./var），不進 git
├─ skyglow.sqlite
├─ nwp/YYYYMMDD/*.json.gz  原始模式回應（含 meteoblue；氣象署 WRF 只存抽出的地點與格點值，GRIB2 原檔用完即刪；雲端只帶近 2 天）
├─ cctv_list.xml  capture_plan.json  camera_candidates.json
├─ export/                 forecast.json、metrics.json、sites.json、review.json、thumbs/（加密縮圖）、refs/
├─ site_build/             部署到 Pages 的內容
└─ preflight.json  review_queue.json  heartbeat.json
```

## 模組相依

```mermaid
flowchart LR
  RH[run_hourly / run_nightly] --> RUN[runner] --> PL[pipeline]
  BF[backfill] --> PL
  BF --> PF
  PL --> PF[preflight] --> OM
  PL --> WIN[windows] --> SUN[geo.sun]
  PL --> LP[geo.lightpath]
  PL --> OM[ingest.openmeteo] --> TR[ingest.transport]
  PL --> MB[ingest.meteoblue]
  PL --> REF[ingest.references] --> MB
  PL --> PHY[models.physics]
  PHY --> FIRE[features.fire]
  PHY --> SEA[features.sea]
  PHY --> GLZ[features.glaze]
  GLZ --> SEA
  FIRE --> PRO[features.profile]
  SEA --> PRO
  FIRE --> SUN
  PHY --> CAL[models.calibrate]
  PL --> REG[models.registry]
  PL --> BT[verify.backtest] --> MET[verify.metrics]
  BT --> EV[verify.events]
  BT --> CAL
  BT --> REG
  PL --> REP[label.reports]
  PL --> FC[label.fire_color]
  PL --> FR[ingest.frames] --> FC
  IP[import_photos] --> SUN
  CAP[capture] --> FR
  FR --> CRY[crypto]
  PL --> CWA[ingest.cwa] --> TR
  PL --> AUX[features.background]
  CAL --> AUX
  ST[state] --> INB[ingest.inbox] --> FR
  ST --> RED[redact]
  TR --> RED
  IN[intake] --> CAMS[cameras]
  PL --> PUB[publish] --> BT
  PUB --> CRY
  PUB --> RED
  PL --> MNT[maintenance]
```

所有模組共用 `settings`、`db`、`timeutil`、`mathutil`。

## 執行流程

每小時（`pipeline.hourly`）：

1. preflight 超過 24 小時就重跑（不含 meteoblue 與 Single Runs，避免耗用額度；上一次的結果沿用）。
2. 建立未來 24 小時事件窗與光路取樣點，寫入 `event_window`、`lightpath_point`。
3. 取資料：模式資料每 3 小時重抓，任一使用中模式的 `meta.json` 顯示有新 run 就提前重抓；氣溶膠每 12 小時；取樣點集合改變時立即重抓。某模式回 HTTP 400 → 重跑 preflight、改用可用模式重抓。抓不到或額度不足時用上一份並在 notes 記錄。有 meteoblue 金鑰時，依「最久沒更新的地點優先」在每日上限內抓 `clouds-3h`。氣象署 WRF 每次先讀 sidecar 的初始時間，有新 run 才下載需要的預報時數（只抽出地點剖面與光路格點，原檔刪除）；有 `CWA_API_KEY` 時每小時抓測站觀測、每 6 小時抓鄉鎮預報。氣象署任何一項失敗都只記在 notes，不影響主要預測。
4. 每個事件窗、每個模式（含 meteoblue、氣象署 WRF 背景成員）各算一次物理分數與特徵，寫入 `feature_snapshot`；只用已啟用的成員合成，寫入 `prediction`（`origin='live'`）。背景特徵（鄉鎮預報、測站）另存 `aux_feature`。
5. 寫出攝影機擷取計畫 `capture_plan.json`；更新對照圖。
6. 匯入 `reports.csv`；對結束 30 分鐘以上、有影像的事件窗做影像判讀（火燒雲、雲海、琉璃光）。
7. 實際觀測標註（`obs_labels`，失敗不擋後續）：太陽事件結束 45 分鐘後抓附近機場的 METAR；結束的雲海／琉璃光時段用上下兩站的觀測；每天一次抓署屬有人站的 30 天逐時歷史（見〈實際觀測標註〉）。
8. 有新標註時，已校準的模型做一次小步長線上更新；更新近 30 天滾動指標（即時與歷史重播分開）、指數分級比對、背景特徵比對；有新標註時另外重算基準比較與背景成員比較（只報告，納不納入仍由每晚判定）。
9. 輸出 `forecast.json`（含近 30 天紀錄與準確度）、`metrics.json`、`sites.json`；寫心跳。

每晚（雲端：每小時 job 在台北 03:00–06:00 之間第一次執行時；本機：`run_nightly`）：`backfill --days 30` 補缺口（額度不夠就下次續補，失敗不擋後續步驟）→ 更新公路局鏡頭清單 → 匯入標註 → 重訓影像判讀器並重判近 30 天 → 產生抽查頁 → 回退檢查 → 重訓挑戰者（含加入背景特徵的版本）並評估是否升級 → 更新 Δ 與模式權重、評估背景成員 → 滾動指標 → 基準比較 → 只有正例的百分位 → PSI 漂移（只看即時預測） → 主動學習清單 → 清理舊資料（模式原始回應 30 天、縮圖與測站觀測 14 天）→ 備份 → 輸出。

## 回測：有沒有發生

每個事件窗最後只問一件事：**這一窗有沒有發生**（`label.occurred`，0／1；另有 0–3 等級）。所有方法都建立在這個二元結果上，差別在於回答的問題不同。只評估事件窗開始前發出的預測（開始後才發的來不及據以行動）；同一窗的多次發布權重合計為 1，每窗只算一票，並依提前時數 0–6／6–12／12–24 小時分組。峰值命中、只有正例的百分位、Δ 與模式權重學習只用開始前最後一次發布。

| 方法 | 回答的問題 | 做法 | 狀態 |
|---|---|---|---|
| 門檻掃描（列聯表） | 拿某個分數當「出發」門檻，會抓到幾成、誤報幾成？ | 門檻 0.05–0.95 每 0.05 一格，算命中率 POD、誤報率 FAR、POFD、CSI、ETS、HSS、PSS、偏差、ORSS；取 PSS 最高者為建議門檻 | 已實作 |
| 相對經濟價值 V(α) | 照預報決定要不要出門，比只看氣候值好多少？ | α = 出門成本／錯過損失，取 0.05、0.1、0.2、0.3、0.5；每個 α 取最佳門檻；1 = 完美、0 = 等於氣候值、負值 = 照做反而吃虧 | 已實作 |
| Murphy 分解 | 分數差是因為「不準」還是「分不出好壞日」？ | Brier = 可靠度 − 解析度 + 不確定度（10 格） | 已實作 |
| 峰值時刻命中 | 有發生時，最紅的時刻抓得準嗎？ | 觀測峰值與預測峰值相差 ≤ 10 分鐘的比例；另存中位數誤差 | 已實作 |
| 強事件 | 能不能分出「明顯」與「普通」？ | 等級 ≥ 2 當正例的 AUC | 已實作 |
| 只有正例的百分位 | 只有「有拍到」的照片、沒有負例時，系統有沒有在那天給高分？ | 該日分數在同地點前後 30 天所有事件窗中的百分位；平均 0.5 = 沒有鑑別力 | 已實作 |
| 基準比較 | 比「什麼都不做」好在哪？ | 同一批事件窗比較：本系統指數、持續性（昨天同一窗有沒有發生）、單一模式成員（ECMWF、GFS、ICON、meteoblue 各自）、簡單規則（畫布曲線 ×（1 − 低雲））；比 AUC、Brier、最佳 PSS | 已實作 |
| 歷史重播 | 上線第一天就有樣本 | Single Runs API；發布時刻前 8 小時已初始化的 run；即時與重播分開統計（`index@hindcast`） | 已實作 |
| 機率式指標 | 機率準不準 | Brier、BSS（同地點同月份發生率為基準）、log loss、AUC、PR-AUC、ECE、可靠度圖，依提前時數 0–6／6–12／12–24 小時分組 | 已實作 |
| 漂移 | 分數分布是否突然改變 | 近 7 天與前 30 天的 PSI（只看即時預測） | 已實作 |
| 成分驗證 | 是哪一個成分錯了？ | 低雲量、雲底高度對 METAR／測站；雲頂與逆溫高度對探空；中高雲對 Himawari 雲型 | 提案（階段 2） |
| Perfect-prog | 是物理公式錯，還是預報錯？ | 用再分析（ERA5）當「完美預報」驅動同一套分數，與觀測比 | 提案 |
| 留一地點交叉驗證 | 學到的東西能不能搬到新地點？ | 每次留一個地點不參與校準，只拿來驗證 | 提案 |
| 鄰域／時間容忍 | 雲海只差一小時算不算對？ | 雲海、琉璃光允許 ±1 小時；相鄰地點互為參考 | 提案 |

標註來源與用途：

| 來源 | `label.source` | 用在哪 | 注意 |
|---|---|---|---|
| 人工回報 `reports.csv` | `report` | 全部驗證、校準、Δ 學習 | 0 也要回報，沒有負例就無法校準 |
| 火燒雲影像判讀 | `webcam` | 與人工一致率 ≥ 85%（≥ 20 窗）後才納入 | 三種影像判讀各自計算一致率、各自解鎖 |
| 雲海影像判讀 | `webcam_sea` | 同上 | 規則門檻是假設值，見〈影像來源與自動判讀〉 |
| 琉璃光影像判讀 | `webcam_glaze` | 同上 | 同上 |
| 照片 EXIF | `exif`（`positive_only=1`） | 只進「只有正例的百分位」 | 不進校準、不進 Δ 學習：拍攝時間中位數不等於最紅時刻 |
| 機場 METAR | `obs_metar`（`quality` 0.5） | 驗證、比對；不進火燒雲校準 | 見〈實際觀測標註〉 |
| 氣象署上下兩站 | `obs_station`（`quality` 0.5） | 驗證、比對、雲海／琉璃光校準 | 見〈實際觀測標註〉 |
| Himawari 衛星 | — | 雲海（低雲層存在與範圍） | 提案 |

歷史重播的限制：

- 模式資料沒有偷看：只用 `run` 初始化時刻 ≤ 發布時刻 − 8 小時的 run。8 小時是保守假設；Open-Meteo 文件明講 `run` 是初始化時刻，不是公開時刻。
- 氣溶膠沒有單一 run 的存檔：重播時用 Air Quality API 的連續時間序列，對「通透」成分是輕微的事後資料。
- 只有指數、沒有機率；有人工標註的日子才會進入校準。只有照片的日子只進「只有正例」評估。

## 實際觀測標註

目的：不用等人工回報，就能用公開的實際觀測檢查「預報的條件有沒有出現」。每一筆都寫進 `label`，`quality` 0.5（人工回報 1.0），排序在人工回報與已驗證的鏡頭判讀之後（同一窗有多種標註時，用排序最前的那一種）。

| 現象 | 來源 | 條件符合的定義 | 用在哪 |
|---|---|---|---|
| 日落火燒雲、朝燒 | 附近機場的 METAR：Iowa Environmental Mesonet 全球存檔（`/cgi-bin/request/asos.py`，每站一次請求；忙碌時回 503，等 5 秒重試一次），抓不到時改用 NOAA Aviation Weather Center API（只有近 15 天） | 太陽事件前後 45 分鐘內最接近的一筆：雲底在離地 6500 呎以上、且高出觀測點 300 m 以上的雲 3/8–7/8（SCT–BKN），觀測點高度的雲不超過 4/8，沒有降水（海邊的觀測點另外不能有霧）。雲底換算成海拔用 IEM 回傳的機場標高；低於山頂 200 m 的雲層記為「腳下雲層」，不算遮擋 | 驗證、指數分級比對、基準比較；每晚的模式權重與背景成員判定也會用（比的是哪個模式把雲況預報得準）；**不拿來校準火燒雲的機率**（只看得到雲況，看不到燒得紅不紅） |
| 雲海、琉璃光 | 氣象署測站：每小時保存的自動站觀測（上方站：與觀測點同高度或更高；下方站：低 500 m 以上）；沒有時改用署屬有人站的 30 天逐時歷史 C-B0024-001（上方站同高度以上、下方站低 400 m 以上、兩站高差至少 200 m、都在 15 km 內） | 時段中間時刻前後 40 分鐘內：下方站濕度 ≥96%、能見度 <2 km 或天氣有「霧」，而且上方站濕度 ≤85%、沒有霧雨與降水 —— 雲頂夾在兩站之間 | 驗證、比對，也可以用來校準（雲頂夾在兩站之間就是雲海的必要條件） |

各觀測點用哪些機場（`scoring.yaml` 的 `observations.metar_stations`）：

| 觀測點 | 機場 | 備註 |
|---|---|---|
| 八里左岸 | RCTP 桃園、RCSS 松山 | 桃園在西南方約 23 km，冬季日落方向 |
| 大屯山主峰 | RCSS 松山、RCTP 桃園 | 松山約 12 km |
| 三仙台 | RCFN 臺東豐年 | 約 50 km，代表性較弱；網頁會顯示實際距離 |
| 太平雲梯 | 不使用 | 嘉義 RCKU 不對外發布報文（IEM 存檔只到 2014-03-10、AWC 也查無）；清泉崗、臺南都在 75 km 外 |
| 合歡山武嶺 | 不使用 | 最近的機場遠、海拔差 3000 m，代表性不夠，改靠鏡頭與人工回報 |

2026-11-28 在 IEM 實查：臺灣網（TW__ASOS）有資料的只有 RCTP、RCSS、RCFN、RCMQ、RCNN、RCKH、RCQC；RCTP、RCSS 每 30 分鐘一筆（31 天 1649、1404 筆），RCFN 夜間不發報（31 天 966 筆）；連續查第 3 個站時 IEM 回 429「Too many requests」，所以程式每站之間停 6 秒、遇到 429 等 20 秒再試。

### 第一次實測（2026-11-28，在開發環境用真實資料重放）

用專案 Release 裡 2026-11-28 14:19 的狀態檔（22 次回推、2 次即時預報）加上從 IEM 抓的真實 METAR，跑同一套標註與驗證程式（數字是那一刻的快照，網站上的數字每小時會隨新標註更新）：

- 機場條件標註 69 個日出日落：日落 46 次中 10 次條件符合、朝燒 23 次中 3 次。
- 指數分級（每窗取事件前最後一次預報，全部是回推預報）：指數 ≥60 時 2 次中 1 次符合，30–60 時 6 次中 3 次，<30 時 58 次中 9 次；AUC 0.85（bootstrap 95% 區間 0.74–0.93）。樣本少，各級的區間很寬（例如 30–60 級是 19%–81%）。
- 和簡單方法比（近 90 天，日落 44 窗）：本系統指數 AUC 0.80，單一模式 DWD ICON 0.83、ECMWF IFS 0.72、NOAA GFS 0.59，「中高雲 × 低雲少」簡單規則 0.79，持續性 0.62。目前**沒有證據顯示集成指數比 ICON 單一模式或簡單規則好**；朝燒 22 窗中本系統 0.95、簡單規則 0.93、GFS 0.90。
- 例子：2026-11-12 日落，松山與桃園機場都報了高雲 BKN、低雲很少（條件符合），回推指數只有大屯山 13.6、八里 12.8 —— 這種漏報會隨標註累積進入校準與模式權重。

限制（要一起看）：

- 機場只看得到雲量與雲底，**看不到火燒雲本身**：條件符合不等於燒得紅，條件不符也可能因為局部雲況而出現。所以網頁一律寫「條件符合率」，不寫「發生率」。
- 機場在平地，山上的觀測點與機場之間可能隔著地形；距離與標高寫在判讀與資料頁。
- 測站濕度判定是雲頂位置的必要條件，不是「看得到雲海」的充分條件（例如雲層破碎、只有谷霧）。
- 30 天逐時歷史只有署屬有人站，目前只有大屯山（鞍部 837 m／竹子湖 607 m）湊得出上下兩站；其他山區觀測點從新版上線那一小時起，靠每小時保存的自動站累積（每小時預報存一次觀測，雲海時段結束後就能標註）。
- IEM 與 AWC 的格式已用真實回應確認（`tests/data/`）；C-B0024-001 要金鑰，取得網址（先試 datastore、再試 fileapi）與巢狀結構在 GitHub 上第一次執行時確認，失敗時錯誤訊息會出現在判讀與資料頁「實際觀測」。

## 資料來源：Open-Meteo、meteoblue、氣象署、Meteograms

| 來源 | 在系統裡的角色 | 需要 | 限制 |
|---|---|---|---|
| Open-Meteo Forecast API（ECMWF IFS 0.25°、NCEP GFS、DWD ICON） | 主要模式資料：雲量、等壓面剖面、降水 | 無金鑰 | 非商業每日 10,000 次；本系統自設每日 8,000 加權次 |
| Open-Meteo Single Runs API | 歷史重播 | 無金鑰 | 多數模式從 2026-04-02 起存檔 |
| Open-Meteo Air Quality API（CAMS） | AOD、PM2.5 | 無金鑰 | 重播時非單一 run |
| meteoblue Free Weather API `clouds-3h` | **背景成員**：只換掉觀測點的低／中／高雲（3 小時一筆，內插到事件時刻），剖面與光路仍用 Open-Meteo 平均；資料超過 48 小時不用 | Secret `METEOBLUE_API_KEY` | 免費一年、1,000 萬 credits；每次呼叫扣 credits，預設每日最多 3 次、各地點輪流；網頁標示 meteoblue 並連回 |
| 氣象署 WRF 3 km（M-A0064） | **背景成員**：地點剖面（濕度、溫度、風、重力位高度）與光路格點的低／中／高雲；檔案裡沒有任何雲的欄位（2026-11-28 實際檔案），雲量一律由相對濕度推算（Sundqvist） | 不需金鑰（AWS 公開資料湖 `s3://cwaopendata`） | 每 6 小時一個預報時間，日出日落時刻的雲量是 6 小時間隔內插，比 Open-Meteo 的逐時粗 |
| 氣象署自動站觀測（O-A0003-001 十分鐘、O-A0001-001 逐時） | **背景特徵**：觀測點附近測站的相對濕度，分成「差不多高或更高」（海拔不低於觀測點減 300 m）與「低 500 m 以上」兩組；只用在事件前 3 小時內 | Secret `CWA_API_KEY` | 測站離觀測點最遠 20 km |
| 氣象署鄉鎮預報（各縣市的「未來 3 天」資料集，例如南投縣 F-D0047-021） | **背景特徵**：降雨機率、天氣描述換成的雲量等級、是否有雨 | 同上 | 沒有雲量欄位，只有文字的天氣現象；3 小時一筆；預報代表點是鄉鎮公所，山上的觀測點可能差很遠（網頁顯示距離） |
| meteoblue 網站頁面 | 每個地點的「7 日」「多模式」連結 | 無 | 只是連結 |
| meteoblue Image API `images/meteogram` | 氣象圖，人工對照 | 同一把金鑰；`references.meteoblue_images.enabled: true` | 也扣 credits，預設關閉；圖會放上公開網頁，請先確認你的金鑰方案允許公開顯示 |
| meteograms.com | 氣象圖，人工對照 | Starter Plan token（試用 3 天，之後每月 1,500 次免費，但要先登記付款資訊）；自行填圖片網址範本 | 網站沒有寫明資料來源模式，所以不進分數；每地點每天 1 張，5 個地點每月約 150 次 |

meteoblue 商業頁寫免費一年 1,000 萬 credits、約可呼叫 2,500 次（實際次數依套件而定）。預設每日 3 次，一年約 1,095 次，在 2,500 次內留了一半以上的餘裕。上線後請到 meteoblue 的 Weather API manager 看 `clouds-3h` 每次實際扣多少，再調 `providers.meteoblue.max_calls_per_day`，或用 `sites` 只指定幾個地點。

免費金鑰的 Clouds 套件只列出 3h／6h／日解析度，所以預設用 `clouds-3h`；有付費金鑰可改成 `clouds-1h`（解析器兩種都接受）。

## 背景資料：氣象署與 meteoblue

氣象署和 meteoblue 加進來會不會讓預測變好，**現在不知道**，要用回測回答。所以它們先以背景資料接進來：照常抓、照常算、全部存檔、網頁看得到，但要等資料證明有幫助，才會影響公開的預測。

| 種類 | 內容 | 平常怎麼處理 | 什麼時候才影響公開預測 |
|---|---|---|---|
| 背景成員（模式） | meteoblue 雲量、氣象署 WRF 3 km | 每小時算出各自的物理分數，存進 `feature_snapshot`，不併入公開的合成分數 | 每晚在**同一批**已標註事件窗上，比較「加入」與「不加入」時的 Brier 分數：至少 30 窗、差值的 bootstrap 95% 區間上界 < 0 才啟用。每晚重算，條件不再成立就退回背景 |
| 背景特徵（校準） | 鄉鎮預報降雨機率、天氣描述換成的雲量等級、有沒有雨；測站上方與下方的相對濕度；缺值旗標（共 7 個） | 存進 `aux_feature`；評估挑戰者時另外訓練一個「加上背景特徵」的版本 | 至少 100 個有背景資料的事件窗、樣本外 Brier 差的 95% 區間上界 < 0，挑戰者才用那個版本；挑戰者還要通過一般的升級條件才會上線 |

設定在 `config/models.yaml`（`shadow: true`）與 `config/scoring.yaml`（`ensemble.shadow_min_windows`、`calibration.aux`）。網頁「背景資料」表列出每個成員的已標註窗數、兩種 Brier 分數與差值區間，以及 WRF 最新的初始時間、選到的測站、鄉鎮對應。

為什麼這麼保守：

- 多模式組合在許多研究中平均勝過單一模式，但 [Weigel 等（2008）](https://doi.org/10.1002/qj.210)用玩具模型說明，多模式能勝過「最好的那個單一模式」，關鍵在單一模式過度自信（離散度不足）；同一團隊在 [EGU 2008 摘要](https://meetings.copernicus.org/www.cosis.net/abstracts/EGU2008/03527/EGU2008-A-03527.pdf)指出，單一模式重新校準後，平均技術可以和多模式相當，視指標而定。本系統每個成員都會經過同一個校準器，所以「多一個成員」的好處不能先假設。
- **推論**（未驗證）：WRF 3 km 比 9–25 km 的全球模式更能表現山區的雲，對雲海可能有幫助；但它每 6 小時一個預報時間，日出日落時刻的雲量是內插出來的，對火燒雲的時間解析度反而較差。哪一個效應大，只有回測能回答。
- meteoblue 的 Meteogram 圖（`images/meteogram`）只當人工對照：圖片沒辦法可靠地讀出數值；同一家的數值資料由 `clouds-3h` 背景成員取得。

## 四種現象的特徵欄位

以下欄位都存在 `feature_snapshot.features`（每個模式一列）。雲量取自觀測點格點，在事件參考時刻做時間內插（相鄰有值的時刻相距 ≤ 3 小時才內插）。meteoblue 成員另有 `source` 與 `meteoblue_age_h`（資料抓取至今的小時數）。

### 日落火燒雲（FIRE_SS）

事件窗：日落前 20 分至日落後 30 分；參考時刻＝日落（astral，含觀測點海拔）。

| 欄位 | 單位 | 來源或算法 | 用途 |
|---|---|---|---|
| `sun_az_deg` | 度 | astral，日落時刻 | 光路方向、視野判斷 |
| `cloud_cover_low` / `_mid` / `_high` | % | Open-Meteo（或 meteoblue 成員），觀測點 | 頭頂、畫布 |
| `canvas_cover` | 0–1 | 0、50、100 km 處 c = 1 −（1 − 中雲）（1 − 高雲），權重 0.5／0.3／0.2 | 畫布成分 |
| `canvas_samples` | 點 | 有資料的畫布取樣點數 | 資料完整度 |
| `mid_mean` / `high_mean` | 0–1 | 加權平均中雲、高雲 | 代表雲高 |
| `h_rep_km` | km | 中雲 5.5 km、高雲 9.5 km 以雲量加權 | θmax |
| `d_rep_km` | km | 以畫布雲量加權的取樣距離 | θmax、光路起點 |
| `upper_saturated_levels` | 層 | 700–300 hPa 中 RH ≥ 95% 的層數 | 超過 3 層畫布 × 0.5 |
| `theta_max_deg` | 度 | arccos((R+h0)/(R+h_rep)) + D/R，h0 = 1 km | 最後光線時刻 |
| `theta_peak_deg` | 度 | θmax − Δ（Δ 初值 0.7°） | 峰值時刻 |
| `path_transmittance` | 0–1 ×5 | θpeak 到 θmax 五個俯角的透光率 | 光路成分取平均 |
| `path_points_blocking` | 點 | 光線低於 2 km 的取樣點數（五個俯角取最大） | 診斷 |
| `path_low_mean` | % | 25–400 km 低雲平均 | 診斷 |
| `path_points_with_data` | 點 | 有低雲資料的取樣點 | 少於一半時光路以 0.6 代替、信心降為低 |
| `low_overhead` | 0–1 | 觀測點低雲；山區依剖面判斷在雲中（1）或雲在腳下（0） | 頭頂成分 |
| `low_overhead_mode` | 文字 | `low_cover`、`in_cloud`、`cloud_below` | 診斷 |
| `rain_prob` | 0–1 | `precipitation_probability`；缺值時以降水量／1 mm | 頭頂成分 |
| `precipitation` | mm | Open-Meteo | 診斷 |
| `aod` | 無因次 | CAMS 550 nm（經 Open-Meteo） | 通透成分 |
| `pm2_5` | µg/m³ | CAMS | 通透成分 |
| `aod_path_mean` | 無因次 | 光路取樣點平均 | 只記錄，供日後學習 |
| `rh2m` | % | Open-Meteo | 通透成分 |
| `f_aod` / `f_pm25` / `f_rh2m` | 0–1 | 通透成分的三個因子 | 診斷 |
| `in_view` | 布林 | 太陽方位是否在 `view_az` | 幾何成分 |

`prediction` 另存：合成分數、模式間標準差、模式數、峰值時刻與區間、最後光線時刻、信心、提前時數、資料延遲、物理與校準模型版本、`origin`（`live` 或 `hindcast`）。

### 朝燒（FIRE_SR）

欄位與日落火燒雲完全相同，差別只有：事件窗為日出前 30 分至日出後 20 分；方位取日出時刻；θmax 對應的是「最早光線」、峰值在最早光線之後、日出之前；校準時 `sunrise = 1`。

### 雲海（SEA）

事件窗：前一晚 20 時至隔天 12 時，逐時（最後一格為 11–12 時）；以該小時中點評估。

| 欄位 | 單位 | 來源或算法 | 用途 |
|---|---|---|---|
| `rh_below_max` | % | 觀測點高度以下各等壓面 RH 最大值 | 低雲層存在 |
| `cloud_base_m` / `cloud_top_m` | m | RH 跨過 95% 的內插高度；取底部低於觀測點的雲層中雲頂最高者 | 雲頂高度、厚度 |
| `dz_m` | m | 觀測點海拔 − 雲頂 | 雲頂高度成分（負值＝在雲中） |
| `lapse_above_c_per_km` | °C/km | 雲頂上下相鄰兩層的溫度差 | 逆溫（大於 0 為逆溫） |
| `wind_top_ms` | m/s | 雲頂高度內插風速 | 雲面平整 |
| `rh_above_top` | % | 雲頂上方第一層 RH | 診斷 |
| `n_levels` / `n_layers` | 個 | 可用等壓面數、飽和層數 | 資料完整度 |
| `cloud_cover_low` / `_mid` / `_high` | % | Open-Meteo，觀測點 | 頭頂視野 |
| `mid_high_pct` | % | 1 −（1 − 中雲）（1 − 高雲） | 頭頂視野 |
| `p_inversion` / `p_wind` | 0–1 | 兩個平整因子 | 診斷 |
| `site_elev_m` | m | sites.yaml | 雲頂高度 |

### 琉璃光（GLAZE）

事件窗：太陽幾何仰角 ≤ −12°（航海暮光結束後到清晨航海暮光前），逐時。

| 欄位 | 單位 | 來源或算法 | 用途 |
|---|---|---|---|
| 雲海全部欄位 | | 同上 | 夜間雲海分數 |
| `sea_layer` / `sea_top` / `sea_flat` / `sea_view` | 0–1 | 雲海四成分 | 診斷 |
| `cloud_thickness_m` | m | 雲頂 − 雲底 | 厚度成分 |
| `sun_alt_deg` | 度 | astral 幾何仰角 | 天黑程度 |
| `moon_alt_deg` | 度 | astral 月亮仰角（UTC 輸入） | 只記錄，供日後學習 |
| `moon_illum` | 0–1 | 由月齡換算的照明比例 | 只記錄，供日後學習 |

燈光指數目前取 `sites.yaml` 的 `light_index`（假設值），之後以 VIIRS 夜光計算。

## 分數公式（初始假設）

以下數字全部來自 `config/scoring.yaml`，是設計文件第六節的初始假設，不是已驗證的參數。

**火燒雲**：S = 100 × 畫布 × 光路 × 頭頂 × 通透 × 幾何（指數 a–e 初值 1）。

- 畫布：雲量 ≤ 5% 為 0，30–70% 為 1，100% 降到 0.25，之間線性（Alpenglow 的 30–70% 經驗區間）。
- 光路：在 θpeak 到 θmax 之間取 5 個太陽俯角，每個俯角計算透光率 T = Π（1 − 低雲量）^(Δx / 50 km)，只計光線高度低於 2 km 的取樣點；取樣點降水 > 0.5 mm 再乘 0.3。光線高度用精確式 z(x) = (R+h)·cos θc / cos(x/R − θc) − R，θc = θ − D/R；文件裡的 h − xθ + x²/2R 是它的小角度近似，12 km 雲高時差約 20 m。未計大氣折射，光照時間是保守下限。
- 頭頂：（1 − 頭頂低雲）^γ ×（1 − 降水機率），γ = 1。
- 通透：AOD 0.2→0.8 由 1 降到 0.4；PM2.5 15→75 µg/m³ 由 1 降到 0.5；RH 75→95% 由 1 降到 0.6；三者相乘，下限 0.2。
- 幾何：太陽方位不在視野內 × 0.3；地平線仰角 ≥ 2° × 0.7。
- 峰值：太陽幾何俯角 = θmax − Δ；區間為各模式峰值的最早到最晚再各加 3 分鐘，學到峰值殘差後再加上 10–90 百分位。

**雲海**：S = 100 × σ((RH_below − 92)/2) × σ((dz − 50)/50)·σ((800 − dz)/300) × σ((Γ + 3)/1)·σ((7 − 風速)/1.5) × σ((80 − 頭頂中高雲)/5)，σ 為 S 形函數。

**琉璃光**：S = 雲海分數 × 燈光指數 × σ((厚度 − 150)/50)·σ((1500 − 厚度)/300) × 天黑程度（−12° 為 0.8，≤ −18° 為 1）。

**多模式合成**：以模式權重做加權平均（初值皆 1，meteoblue 成員權重見 `providers.meteoblue.weight`）；模式間標準差 ≤ 10 且至少兩個模式為「高」信心，≤ 20 為「中」，其餘為「低」；資料超過 12 小時或光路資料不足一律為「低」。

## 機率校準與自我學習

| 機制 | 何時 | 條件 | 做法 |
|---|---|---|---|
| 顯示指數 | 一開始 | — | 網頁顯示 0–100 指數並標示「未校準」 |
| 第一次校準 | 每晚 | 每類 ≥ 150 個已標註事件窗、正負例各 ≥ 30（即時與歷史重播都算） | 邏輯迴歸：logit p = α + β·logit(S/100) + γ·提前時數 + δ·模式差 + 季節（sin、cos 日序）+ 地點類型 ＋ 朝燒旗標；ridge 1.0；半衰期 180 天的時間衰減權重；每個事件窗權重合計 1 |
| 第一次上線 | 每晚 | 滾動樣本外（rolling origin）≥ 60 個事件窗、BSS > 0、ECE ≤ 0.05 | 升為冠軍，網頁該類改顯示百分比 |
| 之後的挑戰者 | 每週日夜間 | 樣本外 ≥ 200 個事件窗；挑戰者減冠軍的 Brier 差 bootstrap 95% 區間上界 < 0；各提前時數區段 Brier 不退步超過 0.005；ECE 不退步超過 0.01 | 升級，舊冠軍退役 |
| 線上更新 | 每小時 | 有新標註且已有校準模型 | SGD 一步（學習率 0.02），版本號加 `+o時間` |
| 自動回退 | 每晚 | 新冠軍上線 7 天內、≥ 20 個事件窗，即時 Brier 比上一版重算結果差 0.01 以上 | 退回上一版（只用即時預測判斷） |
| Δ 學習 | 每晚 | 近 90 天 ≥ 10 個有觀測峰值的正例（人工回報；影像判讀通過一致率門檻後也算） | Δ = 中位數（θmax − 觀測峰值俯角），限制在 0–3°；同時更新峰值殘差 10–90 百分位 |
| 模式權重 | 每晚 | 近 60 天 ≥ 30 個已標註事件窗；每個成員也要 ≥ 30 窗 | 權重 ∝ exp(−(Brier_m − 最小 Brier)/0.02)，平均為 1。只涵蓋部分事件窗的成員（meteoblue）在同一批事件窗上和其他成員配對比較，避免因為只碰到難的日子而被低估 |
| 漂移監控 | 每晚 | — | 近 7 天與前 30 天即時預測分數分布的 PSI，> 0.25 在 notes 警示 |
| 主動學習 | 每晚 | — | 近 7 天沒有人工回報的事件窗（含歷史重播），挑最不確定或影像判讀與預測差最大的 10 個寫入 `review_queue.json` |
| 背景成員 | 每晚 | 每個成員 ≥ 30 個已標註事件窗 | 同一批窗比較加入與不加入的 Brier，差值 95% 區間上界 < 0 才併入公開分數；每晚重算，不成立就退回 |
| 背景特徵 | 每晚建挑戰者時選擇；隨挑戰者升級才生效（已有冠軍時每週日） | ≥ 100 個有背景資料的事件窗 | 多訓練一個加上 7 個背景特徵的版本，樣本外 Brier 差 95% 區間上界 < 0 才讓挑戰者用它 |

標註使用規則（對應文件關卡 2）：

- 人工回報（`report`）一律採用；同一事件窗有人工回報時優先於影像判讀。
- 影像判讀（`webcam`、`webcam_sea`、`webcam_glaze`）各自要等「人工與影像都有標註的事件窗」≥ 20 個且一致率 ≥ 85%，才納入驗證與訓練。`calibration.trust_unvalidated_judges: true` 可以跳過這道關卡，但那時驗證分數衡量的是「預報與判讀規則一致」，不是「預報與實際一致」，不建議。
- `positive_only = 1` 的列不進機率訓練與一般指標；人工回報的 positive-only 可用於峰值時刻，照片 EXIF 只用於「只有正例的百分位」。

## 人工回報格式

`labels/reports.csv`，UTF-8：

```csv
site_id,phenomenon,date,hour,grade,peak_time,positive_only,annotator,note
bali_ferry,FIRE_SS,2026-11-18,,2,17:14,0,rosh,西側中雲整片轉紅
datun,SEA,2026-11-19,6,0,,0,rosh,在霧中看不到雲海
```

- `phenomenon`：`FIRE_SS`、`FIRE_SR`、`SEA`、`GLAZE`；`date` 為台北日期；雲海與琉璃光要填 `hour`（0–23）。
- `grade`：0 沒發生、1 弱、2 明顯、3 強。**0 也要回報**，沒有負例就無法校準。
- `peak_time`：最紅的時刻（HH:MM，台北時間），可空白。
- 同一列重複匯入不會重複計數；刪掉 CSV 中的列不會刪除資料庫裡已匯入的標註。
- 過去的日子也可以補：有 2026-04-02 以後的人工紀錄（含「去了但沒發生」），補進 CSV 後跑 backfill，這些日子就能進入驗證與校準。

照片 EXIF：

```powershell
python -m skyglow.import_photos D:\Photos\2026 --radius-km 3            # 只產生 exif_candidates.csv
python -m skyglow.import_photos D:\Photos\2026 --radius-km 3 --insert   # 另寫入 label（source=exif、positive_only=1）
```

讀取 `DateTimeOriginal`、`OffsetTimeOriginal`（沒有時視為台北時間）與 GPS；拍攝點距離啟用地點 ≤ 3 km、且落在日落前 40 分至後 50 分（朝燒：日出前 50 分至後 40 分）才算數。`exif_candidates.csv` 的欄位與 `reports.csv` 相同，`grade` 留空：人工確認後可把列搬進 `reports.csv`，填上等級就成為完整標註。雲端模式請不要用 `--insert`（它只寫進你電腦上的資料庫）：把確認過的列搬進 `labels/reports.csv` 再 commit，下一小時就會匯入。

## 影像來源與自動判讀

### 用哪裡的影像

| 來源 | 授權與限制 | 本系統 |
|---|---|---|
| 交通部公路局省道即時影像 | 資料集「省道交控路側設備資料」（[data.gov.tw 29817](https://data.gov.tw/en/datasets/29817)）：含 CCTV、VD、CMS，政府資料開放授權條款第 1 版、免費、每 5 分鐘更新。鏡頭清單 `https://thbapp.thb.gov.tw/opendata/cctv/info/cctvs.xml`，每支鏡頭有串流網址，多數另附 `/snapshot` 快照 | **主要來源**。只抓快照（一張 JPEG），沒有快照才讀 MJPEG 串流的第一幀 |
| 自有鏡頭（IP 攝影機、相機定時拍照） | 自己的影像，沒有授權問題 | `capture: folder`（相機軟體把照片存到資料夾，取最新一張）或 `capture: ffmpeg`（RTSP／HLS 抓一幀，需 ffmpeg） |
| 其他有快照網址且允許自動下載的鏡頭 | 個別確認 | `capture: snapshot_url` 或 `capture: mjpeg` |
| YouTube 直播（八里左岸、太平雲梯等） | [YouTube 服務條款](https://www.youtube.com/terms)：除服務明確提供的方式或事先書面許可外，不得存取、下載或以其他方式使用內容 | **排除**。`capture: ffmpeg` 遇到 youtube.com／youtu.be 網址會直接報錯 |
| Windy Webcams API | 免費版圖片網址 10 分鐘失效、每張圖都要連回 Windy、只能用 API 給的網址（[文件](https://api.windy.com/webcams/docs)、[使用條款](https://api.windy.com/webcams/terms)） | 未接。適合人工對照，不適合長期存檔訓練 |

### 找鏡頭與核准（網頁）

公路局清單有上千支鏡頭，絕大多數對著路面。系統不會自己決定哪支能用，只負責找出候選、讓你看一眼再核准：

1. `discover.yml` 每天 12:07 自動替每個啟用的觀測點找一次（方圓 15 km；不到 3 支時列最近的 3 支，最遠 40 km），每支實際抓一張畫面，接著派發每小時 job，清單幾分鐘內出現在判讀與資料頁「鏡頭」。新版第一次在白天（9–16 時）執行每小時預報時，若還沒有候選清單，也會先派發一次。要立刻換地點或半徑，在同一區選地點與半徑（最多 40 km），按「開始找（開 GitHub issue）」→ Submit。
2. 每支候選鏡頭有位置（路線、里程）、距離與相對方位（在觀測點的哪一側）、畫面是否取得與解析度、天空分數與建議；有縮圖密碼時另有一張加密的即時縮圖。**請在白天找**：夜間畫面看不出方向，系統也不會預先勾選。預先勾選只依「畫面上方有沒有平滑明亮的天空」判斷，看不出鏡頭朝東還是朝西，請逐張確認：朝西才留日落、朝東才留朝燒、看得到山谷才留雲海、夜間看得到山下燈光才留琉璃光。
3. 勾選用途，按「核准勾選的鏡頭（開 GitHub issue）」→ Submit。`intake` 寫進 `config/cameras_approved.json` 並 commit，下一小時起開始擷取。要停用，在「已啟用的鏡頭」按移除，同樣開 issue。

本機也可以用指令，結果寫到同一個檔案（環境變數 `SKYGLOW_CAMERAS_APPROVED` 可以改路徑）：

```bash
python -m skyglow.cameras discover                         # 每個啟用地點方圓 15 km 內的鏡頭
python -m skyglow.cameras discover --site wuling --radius-km 5
python -m skyglow.cameras discover --around 24.137,121.276 # 任意座標
python -m skyglow.cameras approve CCTV-26-014A-031-001 --site wuling --use SEA,FIRE_SR
python -m skyglow.cameras list
python -m skyglow.cameras remove CCTV-26-014A-031-001
python -m skyglow.cameras refresh                          # 重新下載清單，列出已消失的鏡頭
```

本機的 `discover` 另外在 `$SKYGLOW_HOME` 寫出 `camera_candidates.html`（含即時快照，只在你的電腦上）。雲端的 `discover` job 只上傳 `candidates.json`，快照原圖隨 runner 結束刪除。

核准結果和 `config/cameras.yaml` 合併使用，同一個 id 以核准檔為準。預設啟用的只有武嶺亭鏡頭 `CCTV-26-014A-031-001`（台 14 甲線）；2026-11-28 打開畫面看過，**主要拍到武嶺停車場，天空只在左上角一小塊**，建議改用下面清單裡的雪厚標尺或小風口。

### 人工檢查過的候選（`config/camera_shortlist.yaml`）

2026-11-28 16:05–16:20 在瀏覽器逐支打開畫面記錄：距離、方位、畫面裡天空約占多少、看得到什麼、適合哪種現象。判讀與資料頁「鏡頭」最上面列出這份清單，公路局鏡頭可以直接勾選核准（預先勾的是建議），YouTube 直播只給連結。

| 觀測點 | 建議 | 說明 |
|---|---|---|
| 八里左岸 | 公路局 `CCTV-12-0610-002-001`（台61 南下 2K+937）、`CCTV-11-0610-000-001`（台61 濱海下 0K+250） | 兩支都在 2.9 km 外、畫面有一半左右是天空，下午 4 點的太陽就在畫面裡（朝日落方向）；另有兩支可用、北觀處觀音山直播可人工看 |
| 大屯山主峰 | 陽管處「陽明書屋遠眺台北盆地」直播（人工） | 公路局最近的鏡頭在 6.7 km 外的淡水市區；陽管處直播看得到盆地雲海與西側天空 |
| 太平雲梯 | 阿里山管理處「太平雲梯」直播（人工） | 公路局鏡頭都在梅山、石棹街道 |
| 合歡山武嶺 | 公路局雪厚標尺 `CCTV-26-014A-032-002`、小風口 `CCTV-44-014A-036-001` | 天空約兩成、看得到遠方稜線；現在啟用的武嶺亭鏡頭不建議 |
| 三仙台 | 東管處「三仙台」直播（人工） | 公路局鏡頭都沿台11線拍路面，看不到東邊海平面 |

YouTube 直播依服務條款不能自動擷取，系統只列連結；人工看到的結果可以用抽查或 `labels/reports.csv` 回報，會成為排序最前的標註。

### 擷取

每小時的 job 依事件窗寫出 `capture_plan.json`；接下來 70 分鐘內有事件窗，就派發 `capture.yml`，依下表間隔擷取到事件窗結束（本機：`python -m skyglow.capture` 擷取一輪）。雲端擷取不保存原圖：在 runner 的記憶體裡算完特徵就丟掉，有縮圖密碼時才另存加密縮圖。

| 現象 | 間隔 | 其他條件 |
|---|---|---|
| 火燒雲 | 120 秒 | 事件窗往前延伸到色彩基準時刻（日落前 30 分；朝燒為日出後 30 分） |
| 雲海 | 600 秒 | 事件窗中點的太陽高度 ≥ −3° 才擷取 |
| 琉璃光 | 900 秒 | — |

同一支鏡頭同時屬於多個事件窗時取最短間隔；每次最多 20 張；請求帶 `User-Agent: skyglow-tw (non-commercial sky forecast verification)`。失敗也會記一列（含原因），網頁「影像判讀」區會顯示每支鏡頭近 24 小時成功與嘗試次數。

### 判讀：每支鏡頭和自己的平常樣子比

不同鏡頭的曝光、白平衡、構圖差很多，固定門檻在一支鏡頭準、換一支就失準。所以每張影像先算天空區（上 45%）與地面區（下 45%）的亮度、對比、飽和度、白色比例、強光比例、邊緣密度、色彩度與暖色比例，再和**同一支鏡頭、同一種現象、近 30 天**的中位數與 MAD 比，換算成 z 分數（每支鏡頭至少 30 張才開始判讀）。

| 現象 | 訊號 | 起步規則（`scoring.yaml` → `labels.rules`，都是假設值） |
|---|---|---|
| 火燒雲 | 相對於日落前 30 分（朝燒為日出後 30 分）的暖色像素比例增量、色彩度增量、亮度增量 | 暖色增量 0.03／0.10／0.25 分三級，色彩度增量 ≥ 5 |
| 雲海 | 地面區變白且變平滑：白色比例 z − 邊緣密度 z | ≥ 3 判有、≥ 5 判強；若超過一半畫面「連天空都灰白」（天空飽和度 < 0.12、全畫面白色 z ≥ 1、邊緣 z ≤ −1），判定鏡頭在雲裡（起霧），不算雲海 |
| 琉璃光 | 地面區整片均勻變亮（雲層反射燈光），而不是多了幾個亮點：地面亮度 z − max(強光比例 z, 0) | ≥ 3 判有、≥ 5 判強 |

規則判讀的品質權重是 0.3（人工回報是 1.0），在網頁標示為 `rule:<鏡頭>`。

### 自我學習

1. **網頁抽查**：網頁「抽查：判讀器最沒把握的時段」列出近 7 天判讀器最沒把握的事件窗（機率接近 0.5、多支鏡頭意見不一、仍在用規則），每窗顯示第一張、最亮一張、最後一張縮圖（要輸入縮圖密碼）。點選「沒發生／弱／明顯／強」（可填最明顯時刻），按「送出抽查結果（開 GitHub issue）」→ Submit，`intake` 把這幾列寫進 `labels/reports.csv`，下一小時匯入。維持「看不出來」的不會送出。本機模式另有 `review/index.html`。
2. **每支鏡頭各自學**：每晚對每支鏡頭、每類現象，拿近 365 天有人工回報的事件窗訓練邏輯迴歸（ridge 1.0；特徵就是上表的訊號與各個 z 分數）。條件是 ≥ 20 窗、正負例各 ≥ 5。準確率用 k 折交叉驗證（k = min(5, 正例數, 負例數)）的樣本外預測計算；訓練集裡的事件窗也用樣本外預測重新判讀，判讀器不會替自己背過答案的窗打分數。
3. **學會之後取代規則**：該鏡頭改用學到的判讀器（網頁標示 `learned:<鏡頭>`），並重判近 30 天。
4. **什麼時候才算數**：三種影像判讀各自計算「與人工一致率」，≥ 20 窗且 ≥ 85% 才納入驗證與機率校準（`calibration.label_agreement_min_n`、`label_agreement_min`）。沒過關之前只在網頁顯示，不影響任何分數。

### 影像保存與隱私

道路鏡頭可能拍到車牌與行人，所以原始影像不放上網。

- **雲端（預設）**：原始影像**任何地方都不存**，只存數值特徵（亮度、色彩度、暖色比例、白色比例、邊緣密度等）；影像判讀只需要這些特徵。
- **設定 `SKYGLOW_VIEW_KEY` 時**：每支鏡頭、每個事件窗只留第一張、最亮一張、最後一張，縮成 480 px 寬的 JPEG 後以 AES-256-GCM 加密；金鑰由密碼經 PBKDF2-SHA256 60 萬次導出，salt 含 repo 名稱。加密檔放在 Release 資產與網頁上，**任何人都下載得到，沒有密碼解不開**；網頁在你的瀏覽器裡用 WebCrypto 解密，密碼不會送出，只存在瀏覽器（勾「記住在這台裝置」才會跨分頁保留）。縮圖保留 14 天。
- **推論**：加密檔是公開的，離線猜密碼只會被 60 萬次迭代拖慢，所以密碼強度就是全部的保護。密碼外洩時更換 Secret；用舊密碼加密的縮圖要等 14 天保留期與 7 份每日備份輪替完才會消失，急的話到 Releases 手動刪除舊的 `state-*`、`backup-*` 資產。
- **本機模式**：影像存在 `$SKYGLOW_HOME/frames`，不公開；近 30 天全部保留，30–365 天每支鏡頭每個事件窗只留三張，有人工回報的事件窗全部保留，超過 365 天刪除。
- 除了 GitHub（存放加密檔）之外，影像不會送到任何第三方服務。

### 提案（未實作）

- **衛星判讀雲海**：氣象署開放資料有向日葵九號觀測資料（[data.gov.tw 142695](https://data.gov.tw/dataset/142695)，需授權碼）；NASA GIBS 有 Himawari AHI Band 3（可見光紅）與 Band 13（紅外）圖層，不需金鑰（[GIBS 圖層目錄](https://nasa-gibs.github.io/gibs-api-docs/available-visualizations/)）。可見光在白天能看出山谷裡的低雲，和鏡頭互相驗證；GIBS 圖層解析度 1–2 km，看不出單一山谷的細節。
- **八里左岸**：向新北市政府觀光旅遊局詢問能否提供快照網址或授權。
- **自有鏡頭**：在觀景點架一台對著固定方向的相機，用 `folder` 或 `ffmpeg` 接上，是品質最好、授權最單純的來源。

## 資料庫綱要

文件第五節列了 13 張表。實作其中 11 張，外加 `meta` 與雲端版新增的四張：

| 表 | 主鍵 | 內容 |
|---|---|---|
| `site` | site_id | 由 sites.yaml 同步 |
| `event_window` | window_id = 地點\|現象\|日期或小時 | 起訖、參考時刻、太陽方位 |
| `lightpath_point` | window_id, dist_km | 取樣點與對齊後格點 |
| `nwp_run` | fetch_id | 種類（site、path、aq、meteoblue、cwa_wrf、cwa_town、preflight、hc_site、hc_path、hc_aq）、抓取時間、加權計次、狀態、原始檔路徑、run 初始時間 |
| `feature_snapshot` | issue_time, window_id, model | 分數、成分、特徵、資料延遲 |
| `prediction` | issue_time, window_id | 提前時數、指數、機率、峰值與區間、最後／最早光線、信心、版本、`origin` |
| `label` | window_id, source | 是否發生、0–3 等級、觀測峰值、品質、是否只有正例 |
| `frame` | frame_id | 擷取影像、所屬事件窗與現象、色彩度、暖色比例、亮度、完整特徵（JSON）、失敗原因 |
| `model_registry` | model_version | 類型、參數、驗證指標、狀態、上一版 |
| `metric_rollup` | date, phenomenon, model_version, lead_bucket | n、Brier、BSS、log loss、AUC、PR-AUC、ECE、峰值誤差、精確率、召回率、可靠度；`extra` 存事件式分數、峰值命中與強事件 |
| `run_log` | run_id | 觸發方式、各步驟耗時、錯誤（金鑰已遮蔽）、git sha |
| `thumb` | window_id, camera_id, slot | 加密縮圖（first／peak／last 三格）、時間、亮度 |
| `station` | station_id | 氣象署測站座標、海拔、縣市鄉鎮 |
| `obs` | station_id, ts, source | 測站觀測（JSON；保留 14 天） |
| `aux_feature` | issue_time, window_id | 背景特徵（鄉鎮預報與測站） |

`meta` 另存 `preflight`、`baselines`、`positive_only`、`drift`、`review_queue`、`judges`（學習型判讀器參數）、`judges_summary`、`cameras_refresh` 與各模式最新 run 時間；雲端版另存 `cwa_wrf_status`、`cwa_wrf_inventory`（GRIB2 實際有哪些變數）、`cwa_wrf_error`、`cwa_obs_status`、`cwa_town_status`、`shadow_eval`（背景成員評估）。舊資料庫第一次連線時會自動補上 `prediction.origin`、`metric_rollup.extra`、`frame.features`、`frame.phenomenon` 四個欄位。

未實作：`nwp_value` 改成 `$SKYGLOW_HOME/nwp/` 依日期分區的壓縮原始回應（避免 Parquet 依賴）；METAR、Himawari 的觀測表留待接上。

## API 額度

Open-Meteo 計次規則：地點數 × max(1, 變數數 × 模式數 / 10) × max(1, 天數 / 14)；metadata（`meta.json`）不計。以預設設定（5 個啟用地點、2026/11/18 的 54 個光路格點）計算：

| 項目 | 每次加權 | 每日次數 | 每日加權 |
|---|---|---|---|
| 地點剖面：47 個變數 × 3 模式 | 70.5 | 8–24（有新 run 就提前重抓） | 564–1,692 |
| 光路：4 個變數 × 3 模式 | 64.8 | 8–24 | 518–1,555 |
| 氣溶膠：59 點 × 2 個變數 | 59 | 2 | 118 |
| preflight | 約 10 | 1 | 約 10 |
| 即時合計 | | | 約 1,210–3,375 |
| 歷史重播 | 每天約 194 | — | 30 天約 5,830 |

免費版上限為每日 10,000 次；程式另設每分 500、每小時 4,000、每日 8,000 的安全上限，超過時即時預測改用上一份資料、歷史重播停在當天，下次接著補。歷史重播另外要留額度給即時預測：每小時最多用到 3,400、過去 24 小時合計最多 4,500（`budget.backfill_reserve_hour`、`backfill_reserve_day`）。2026-11-28 第一次 bootstrap 時還沒有這條規則，30 天重播用光了該小時的額度，第一次即時預測因此沒有任何模式資料。免費版限非商業用途，並須標示 Open-Meteo 與資料來源（網頁頁尾已加）。meteoblue 的額度另計，見上一節。

## 已知限制與未驗證事項

已查證（附來源）：

- `elevation`（可逗號分隔、`nan` 停用降尺度）、`cell_selection`（land／sea／nearest，預設 land）、`wind_speed_unit=ms`、`timeformat=unixtime`、多地點回傳為串列、等壓面變數命名與層別：[Open-Meteo Forecast API 文件](https://open-meteo.com/en/docs)。
- 多模式回應的鍵名為 `變數_模式`；ECMWF IFS 0.25° 沒有 975／950／900／800 hPa、ICON 沒有 975 hPa；metadata 網址為 `https://api.open-meteo.com/data/{model}/static/meta.json`：讀 [Open-Meteo 伺服器原始碼](https://github.com/open-meteo/open-meteo)（commit 81125ba9，2026-11-17）確認。preflight 上線時會再實測一次。
- 各模式資料都由 Open-Meteo 內插成逐時：[ECMWF API 文件](https://open-meteo.com/en/docs/ecmwf-api)。
- Single Runs API：`run=` 為初始化時刻（不是公開時刻）、ECMWF IFS 從 2024 年 3 月、其他模式從 2026-04-02 起存檔：[Single Runs API 文件](https://open-meteo.com/en/docs/single-runs-api)；其餘參數與 Forecast API 相同：[Open-Meteo 公告](https://openmeteo.substack.com/p/single-runs-api)。
- 2026-11-30 後 `dwd_icon_global`／`_eu`／`_d2` 改用原生網格，能見度不再提供：[DWD ICON API 文件](https://open-meteo.com/en/docs/dwd-api)。本系統用 `dwd_icon_seamless`，`meta_ids` 同時看 `dwd_icon` 與 `dwd_icon_global_native`。
- CAMS `aerosol_optical_depth`（550 nm）、`pm2_5`、須標示來源：[Open-Meteo Air Quality API 文件](https://open-meteo.com/en/docs/air-quality-api)。
- meteoblue Free Weather API 免費一年、1,000 萬 credits、約 2,500 次呼叫：[Free Weather API](https://business.meteoblue.com/products/weather-apis/free-weather-api)、[Free Weather API 文件](https://docs.meteoblue.com/en/weather-apis/free-weather-api/overview)；免費金鑰的 Clouds 套件為 3h／6h／日：[Forecast API configurator](https://docs.meteoblue.com/en/weather-apis/forecast-api/forecast-api-configurator)；Clouds 套件含低／中／高雲、日照時數、能見度：[Forecast API 套件](https://content.meteoblue.com/en/business-solutions/weather-apis/forecast-api)；packages 網址格式：[meteoblue API 總覽](https://docs.meteoblue.com/en/weather-apis/introduction/overview)。
- meteograms.com 嵌入需要 API token、網站沒有寫資料來源模式：[meteograms.com](https://meteograms.com/)；示範 token 只限預設地點、Starter Plan 試用 3 天後每月 1,500 次免費且要登記付款資訊：[dashboard](https://dashboard.meteograms.com)。
- GitHub 排程支援 `timezone`：[GitHub Changelog 2026-03-19](https://github.blog/changelog/2026-03-19-github-actions-late-march-2026-updates/)。其餘 GitHub 的限制見〈雲端的限制〉。
- IEM 的 METAR 存檔涵蓋全球機場、資料來自 NOAAPort、MADIS 與 NCEI ISD：[IEM 資料集說明](https://mesonet.agron.iastate.edu/info/datasets/metar.html)；`asos.py` 有依 IP 的流量限制、忙碌時回 503：[asos.py 說明](https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?help)。
- AWC Data API 的 METAR 端點接受 `ids`、`format=json`、`hours`：[AWC Data API](https://aviationweather.gov/data/api/help)。
- 氣象署 C-B0024-001 是「30 天觀測資料－地面測站觀測資料」，逐時，欄位含測站代碼、觀測時間、氣壓、溫度、相對濕度、風、降水量、日照時數，每天更新：[氣象署產品說明文件 2-3-2](https://www.cwa.gov.tw/Data/data_catalog/2-3-2.pdf)、[政府資料開放平臺 9206](https://data.gov.tw/dataset/9206)。

未在 GitHub 上實際跑過（第一次執行時確認，失敗會顯示在判讀與資料頁）：

- IEM `asos.py` 加上 `latlon=yes&elev=yes` 時的欄位名稱（程式讀 `lat`、`lon`、`elevation`；讀不到時距離顯示「座標未取得」，雲底改用設定檔裡的機場標高）。
- C-B0024-001 先試資料庫 API（`/api/v1/rest/datastore/C-B0024-001`），不行再試檔案 API（`/fileapi/v1/opendataapi/C-B0024-001`）；JSON 的巢狀結構未確認，解析器不假設層次，只找「有測站代碼的物件」與其下「有觀測時間與濕度的物件」。
- 氣象署開放資料放在 AWS 公開資料湖 `s3://cwaopendata`（ap-northeast-1），不需 AWS 帳號：[Registry of Open Data on AWS](https://registry.opendata.aws/cwa_opendata)。
- 氣象署 WRF 資料集：15 與 3 公里解析度、第 0–84 小時、GRIB2、每 6 小時更新、免費、政府資料開放授權條款第 1 版：[data.gov.tw 58977](https://data.gov.tw/dataset/58977)。
- 鄉鎮預報：368 鄉鎮市區，未來 3 天逐 3 小時有溫度、露點、相對溼度、降雨機率、風向、風速、舒適度、體感溫度、天氣現象、綜合描述 10 項，**沒有雲量**；一天發布 4 次：[氣象署產品說明 1-1-1](https://www.cwa.gov.tw/Data/data_catalog/1-1-1.pdf)。
- meteoblue Image API 的 `images/meteogram` 端點：[Forecast Images 文件](https://docs.meteoblue.com/en/weather-apis/images-api/forecast-images)；meteoblue 也提醒 API 金鑰要保密：[API 總覽](https://docs.meteoblue.com/en/weather-apis/introduction/overview)。
- 地點座標與海拔：見 `sites.yaml` 每筆的 `source`。

未查證（程式已做防呆，上線第一天請看 `preflight.json` 與網頁「資料來源檢查」）：

- meteoblue `clouds-3h` 每次扣多少 credits：我開的頁面都沒寫，只有「約 2,500 次」的平均說法。
- meteoblue 的使用條件：[舊版說明頁](https://content.meteoblue.com/en/business-solutions/weather-apis/free-weather-api)要求確認非商業用途、寫 5,000 次呼叫；新的商業頁比較表卻在免費方案打勾「Commercial use」。兩頁都沒寫是否要求標示來源，網頁仍保守標示並連回。本專案是非商業用途，兩種寫法下都可用。
- meteoblue 回應的區塊與欄位名（`data_3h`／`data_1h` 裡的 `lowclouds`、`midclouds`、`highclouds`）：欄位名與 meteoblue History API 文件及第三方 [ioBroker.meteoblue](https://github.com/ice987987/ioBroker.meteoblue) 一致，區塊名是推定，沒有用真金鑰測過。不符時解析器會列出實際欄位、preflight 標示失敗、該成員停用，不影響其他模式。
- meteoblue 3 小時一筆的時間戳記代表該時刻或該 3 小時平均，文件沒寫；事件時刻的雲量因此有約 ±1.5 小時的不確定。
- Single Runs API 是否接受 `start_date`／`end_date` 與 `cell_selection`：文件說參數與 Forecast API 相同，preflight 會實測；不接受日期範圍時改抓整個 run。
- 8 小時的「發布延遲」是保守假設；之後可以用每小時記下的 `last_run_availability_time` 改成實測值。
- meteograms.com 的圖片網址範本、是否允許由伺服器抓圖再放上公開網頁：dashboard 沒寫，需要你取得 token 後確認再填入。
- 二延平步道觀雲平台的座標：沒有可信來源，設為停用。
- 色彩判讀、雲海、琉璃光的所有門檻，以及光路「2 km 低雲頂」等物理參數：都是初始假設。
- 公路局 `cctvs.xml` 的實際標籤名稱：開發環境連不到該網域，標籤是從搜尋摘要與第三方整理推定。解析器因此不綁標籤：只要元素底下有 `CCTVID` 就當一筆，快照網址認「欄位名含 snapshot／image」或「網址以 `/snapshot` 結尾」。第一次 discover 請看解析出幾支、有沒有快照。
- 武嶺亭鏡頭的 id、座標與拍攝方向：取自第三方鏡頭列表，未經官方清單確認；不在清單裡時每次擷取都會記錯誤，每晚的 `refresh` 也會列出。
- 雲海與琉璃光的基準取近 30 天的中位數：某段時間雲海出現率接近一半時，基準會被「有雲海」的畫面拉走，z 分數變小。學習型判讀器能部分修正，但需要人工抽查。
- 很多道路鏡頭夜間切換成紅外線黑白畫面，琉璃光的暖色特徵會失效，只剩亮度訊號。
- 擷取時間記的是下載時間；快照本身若有快取延遲，文件沒寫，無法校正。
- 公路局沒有寫快照的使用頻率上限；本系統每支鏡頭最快 2 分鐘一張、只在事件窗內，屬保守用量。
- 2026-11-28 第一次在 GitHub 上跑 `probe`：Open-Meteo、公路局清單（2,360 支）與一張快照、氣象署 WRF（AWS，6 小時預報檔 182 MB）、氣象署測站（363 站）都連得到。其餘 workflow 還沒有完整跑過；Release 上傳、Pages 部署、issue 觸發只用假的 GitHub API 測過。
- 公路局：從 GitHub runner 抓得到單張快照，但事件窗內連續擷取會不會被限速還沒測。
- 氣象署 WRF 的檔名（`Model/M-A0064-{預報時數:03d}.grb2`）與 sidecar `.json` 的格式來自第三方程式碼與 [Windy 論壇貼文](https://community.windy.com/topic/31647/numerical-models-from-central-weather-administration-taiwan)，2026-11-28 已實際讀到檔案。實際內容（`cwa_wrf_inventory`）：Lambert 投影 1158×673 = 779,334 格點、simple packing；等壓面只有 1000、925、850、700、500、400、300、250、200、150、100 hPa 共 11 層，每層有重力位高度、溫度、u、v、垂直速度、相對濕度；地面有氣壓、累積降水、2 m 溫度／露點／比濕／相對濕度、10 m 風、地表溫度、地面淨短波輻射、海平面氣壓。**沒有任何雲的欄位**，所以雲量一律由相對濕度推算（Sundqvist，臨界值低／中／高雲 0.80／0.70／0.60 是假設），而且 850 hPa 以下只有 1000、925、850 三層，雲海那種薄的逆溫層很可能解析不出來（推論）。
- 鄉鎮預報：原本設定的 F-D0047-089 實際只回傳 22 個地點，是全臺縣市層級，不是鄉鎮；已改用各縣市自己的資料集。五個縣市的編號是依編號規則推得（見 `config/models.yaml` 的說明），程式會檢查回傳的縣市名稱，對不上就報錯、不使用；第一次執行後請看網頁「背景資料」的鄉鎮預報那一行。
- 2026-11-28 第一次 bootstrap 的抓資料步驟花了 3,053 秒，當時 Open-Meteo 已因額度而跳過，所以時間幾乎都在氣象署 WRF（推論）。原因很可能是 eccodes 的逐點最近格點查詢：格點不是經緯度網格（WRF 通常是 Lambert）時，每查一點都重算整個格點的座標；本機實測 80 萬格點每點 0.22 秒，10,201 個光路格點約 38 分鐘。已改成一次讀出座標後分格查詢，同樣規模 0.4 秒；1158×673 格點、73 個欄位的合成檔，解一個檔 0.8 秒。實際的格點種類、下載秒數與解碼秒數會顯示在網頁背景資料。每個新的 WRF run 要下載約 6 個檔、約 1.1 GB；整段下載超過 15 分鐘就放棄這個 run，等下一個 run 再試。
- 氣象署 API（測站、鄉鎮預報）的 JSON 結構：解析器同時接受兩種大小寫的欄位名稱，但沒有用真授權碼測過；鄉鎮預報天氣描述換成雲量等級的對照表是自訂的。
- 60 天規則下，bot 推的空 commit 算不算「活動」：沒有查到 GitHub 的說明。
- GitHub runner 的對外 IP 由很多使用者共用，若有人大量抓同一個網站，公路局或氣象署可能限速或封鎖該段 IP：推論，未測。

物理與資料限制：

- 9–25 km 的全球模式解析不了山谷低雲與局地霧；雲海、琉璃光的分數只能當條件指標。
- 低於模式地形的等壓面是外插值，深谷中的雲底高度不可靠。
- 地平線仰角目前是每個地點一個常數，DEM 前處理之後才會依方位計算。

## 測試

```bash
pip install -r requirements-dev.txt
python -m pytest            # 120 個測試，約 1 分鐘
actionlint .github/workflows/*.yml   # 選用：workflow 語法與 shell 檢查
```

全部離線，假 API 只存在於 `tests/synthetic.py`，影像測試用 PIL 畫的合成畫面，氣象署 WRF 用 eccodes 寫出的合成 GRIB2：幾何（θmax 封閉式、光線掠過高度、日落方位、俯角反推時刻）、API 參數與解析、額度控管、跨 3 小時缺值內插、物理分數、機率與事件式指標（列聯表手算對照、經濟價值、Murphy 分解恆等式）、邏輯迴歸、配對 Brier（部分涵蓋的成員）、標註匯入與影像判讀、preflight（模式被拒 400、3 小時一筆的模式、Single Runs 不接受日期範圍）、執行中模式被撤時自動改用可用模式、meteoblue 1 小時與 3 小時回應解析與輪流抓取、對照圖網址、歷史重播的「沒有偷看」檢查與續跑、照片 EXIF 配對、公路局清單解析、快照與 MJPEG 第一幀、拒絕 YouTube 網址、discover → approve → 事件窗內擷取、雲海／起霧／琉璃光規則判讀、學出判讀器並通過一致率關卡、影像保存的稀疏化、一個模擬 10 天的端到端學習迴圈。

METAR 與 AWC 的測試輸入都是真實回應（`tests/data/`，查詢參數、抓取時間與檔案雜湊寫在該資料夾的 README），測站觀測用的是專案備份裡氣象署的真實回應。其餘測試輸入（合成影像、合成 GRIB2、`tests/synthetic.py` 的 Open-Meteo 替身）只用來檢查管線機制，不會進入正式資料庫或網頁；正式程式路徑只有真的連線。

實際觀測標註新增：METAR 雲層、能見度、天氣現象（含單獨的 TS、VCSH 不算降水、TEMPO 之後不讀）、山頂觀測點忽略腳下雲層、日期跨月、IEM CSV 與 AWC JSON 解析、30 天歷史的兩種巢狀格式與故障值、有人站上下配對、已標註的時段不重抓、抓不到的時段 3 小時後重試且 36 小時後停止、自動站優先再改用有人站、歷史檔抓取失敗只記錄不中斷（錯誤訊息不含金鑰）、標註進入指數分級比對與網頁近 30 天紀錄、機場離線時每小時預測照常發布、兩個網頁分開建置、鏡頭方位與「最近 3 支」補位。

雲端版新增：檔名在 Windows 上合法（不用 CON、AUX、NUL 等保留名稱、沒有只差大小寫的檔名）、狀態檔上傳與取回（資料庫與原始回應還原、只留兩份、每天一份備份、拒絕解壓到資料夾外）、擷取迴圈的間隔與上傳、上傳檔併入（去重、三格縮圖）、沒有密碼時完全不存影像、加密與解密（含錯誤密碼）、`intake` 的四種指令、WRF 讀檔（有雲量欄位與要推算兩種）、測站與鄉鎮預報解析、背景成員要回測證明才啟用、背景特徵只有在有幫助時才被選用、WRF 只在有新 run 時下載、網頁抽查資料與縮圖（發布的網站裡沒有任何未加密的 JPEG）、每晚學習的時間判斷，以及 API 金鑰不會出現在錯誤訊息、狀態檔與網頁檔案裡。

## 資料來源與授權標示

- 天氣模式：Open-Meteo（CC BY 4.0），整合 ECMWF、NOAA GFS、DWD ICON。
- 氣溶膠：Copernicus Atmosphere Monitoring Service，經 Open-Meteo Air Quality API。
- meteoblue（有設定金鑰時）：網頁頁尾與對照圖下方顯示「Weather data by meteoblue」並連回 meteoblue（保守做法，條款是否要求待確認）。
- meteograms.com：只當對照圖，圖下連回原網站。
- 即時影像：交通部公路局「省道交控路側設備資料」，政府資料開放授權條款第 1 版。原始影像不公開；只有設定密碼時才保存加密縮圖。
- 氣象署：數值預報 WRF、自動站觀測、鄉鎮預報，交通部中央氣象署，政府資料開放授權條款第 1 版（網頁頁尾已標示）。
- 太陽與月亮位置：astral 套件。
- 色彩度公式：Hasler & Süsstrunk (2003)，依 pyimagesearch 的轉述實作。
