# 探空／福衛七號掩星 vs 預報剖面（暫時性分析分支）

這個分支只放一次性的比對分析，不會合併回 main；看完結果可以直接在 GitHub 刪除 `analysis/soundings` 分支。

- `compare.py`：抓資料、配對、計分。
- `.github/workflows/sounding-compare.yml`：每次推送到本分支就用 `run_args.txt` 的參數跑一次，結果寫回 `results/`。

## 資料來源

| 資料 | 來源 | 授權 |
|---|---|---|
| 探空（台灣：臺北 46692、花蓮 46699、彭佳嶼 46695） | 氣象署氣候服務入口網 SkewTDiagram 的斜溫圖 GIF，程式讀圖（`--sondes cwa`） | © 交通部中央氣象署；圖檔不存入 repo，只存讀出的數值 |
| 探空（台灣周邊 500 km 內：石垣島、廈門、福州、汕頭） | NOAA NCEI NWSTG 全球高空 BUFR 月檔（GTS，`--sondes nwstg`） | 美國政府公開資料 |
| 福衛七號／COSMIC-2 掩星 | UCAR COSMIC Program，CDAAC 近即時 level2 `wetPf2`（1D-Var 溫濕度）與 `bfrPrf`（觀測折射率） | UCAR 資料使用條款，需註明來源 |
| 預報剖面 | Open-Meteo Single Runs API：`ecmwf_ifs025`、`ncep_gfs_seamless`、`dwd_icon_seamless` | CC BY 4.0 |

## 計分方式

- 相符率：同一層次預報溫度與觀測差 ≤1 °C 且露點差 ≤2 °C 的比例；每個模式都用完全相同的探空與層次（交集）。
- 掩星另以折射率比較（不依賴模式背景場）：模式由 T、RH、P 算 N＝77.6P/T＋3.73×10⁵e/T²，與 `bfrPrf` 的觀測折射率比相對差。
- `wetPf2` 的溫度與水氣是 1D-Var 反演，初始猜測是 ECMWF（檔案 `fgsPrf`＝`echPrf`），與 ECMWF 的比較會占便宜；主要結果只用觀測折射率涵蓋到的高度。
- 台灣本身的探空（板橋 46692、花蓮 46699）不在 IGRA2（2023 年後無資料）也不在 2026 年 10 月的 NWSTG 檔，因此以周邊測站代替。
- Open-Meteo Single Runs 封存的預報只有標準氣壓層（1000/925/850/700/600/500/400/300 hPa…），三個模式都用同一組層次比對。
- 雲海相關特徵（1000–700 hPa）：RH≥95% 飽和層（底 <2500 m）與逆溫的有無一致率，沿用 skyglow-tw 的 `saturated_layers`。
- 95% 信賴區間用以探空（或掩星剖面）為單位的 bootstrap。

## 氣象署斜溫圖讀圖

- 圖的座標（950×950）：等壓線 y＝831.0−330.8·ln(1000/p)，等溫線 45°、9.917 px/°C，底框 y＝862 處 x＝156 為 −20 °C。
- 溫度線取純色 (2,2,254) 的長連通段（乾絕熱線與 CIN/CAPE 斜線是較淺的藍，不會混入）；露點取 (255,0,0)；露點線藏在溫度線下（或反之）且兩線在空隙兩端相接時視為飽和。
- 每層讀值附半寬不確定度，>1 °C（露點近乎水平的一段）或超出左框（太乾）的讀值不計分。
- 檢核：每張圖印有 K 指數與 Total Totals，用讀出的 850/700/500 hPa 重算後對照（`results/cwa_chart_qc.csv`）。
