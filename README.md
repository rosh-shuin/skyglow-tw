# 探空／福衛七號掩星 vs 預報剖面（暫時性分析分支）

這個分支只放一次性的比對分析，不會合併回 main；看完結果可以直接在 GitHub 刪除 `analysis/soundings` 分支。

- `compare.py`：抓資料、配對、計分。
- `.github/workflows/sounding-compare.yml`：每次推送到本分支就用 `run_args.txt` 的參數跑一次，結果寫回 `results/`。

## 資料來源

| 資料 | 來源 | 授權 |
|---|---|---|
| 探空（台灣周邊 500 km 內：石垣島、廈門、福州、汕頭） | NOAA NCEI NWSTG 全球高空 BUFR 月檔（GTS） | 美國政府公開資料 |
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
