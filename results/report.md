# 探空 / 福衛七號掩星 vs 預報剖面

期間 2026-10-01T00:00:00+00:00 – 2026-12-04T12:00:00+00:00（UTC）；相符＝T 差 ≤1 °C 且 Td 差 ≤2 °C。

## 探空，預報提前 12 小時（278 次探空、1489 個層次，1000–500 hPa）

| 模式 | 相符率 | T RMSE | Td RMSE | T 偏差 | Td 偏差 |
|---|---|---|---|---|---|
| ECMWF IFS 0.25° | 57.15% | 0.82 | 3.38 | 0.02 | 0.32 |
| GFS | 49.90% | 0.92 | 3.80 | -0.35 | 0.11 |
| ICON | 56.28% | 0.77 | 3.70 | 0.09 | 0.07 |
| JMA MSM | 46.54% | 0.91 | 4.84 | 0.04 | -0.65 |
| 基準：期間平均探空 | 10.74% | 3.03 | 7.87 | 0.11 | -0.01 |
| 基準：前一天探空 | 19.11% | 2.27 | 8.77 | 0.04 | -0.32 |

## 探空，預報提前 24 小時（291 次探空、1553 個層次，1000–500 hPa）

| 模式 | 相符率 | T RMSE | Td RMSE | T 偏差 | Td 偏差 |
|---|---|---|---|---|---|
| ECMWF IFS 0.25° | 52.74% | 0.87 | 3.83 | -0.02 | 0.36 |
| GFS | 46.62% | 1.02 | 4.17 | -0.43 | 0.18 |
| ICON | 54.86% | 0.88 | 4.24 | 0.07 | 0.13 |
| JMA MSM | 41.40% | 1.02 | 5.09 | 0.04 | -0.76 |
| 基準：期間平均探空 | 10.95% | 2.99 | 7.89 | -0.01 | -0.14 |
| 基準：前一天探空 | 19.41% | 2.20 | 8.78 | -0.06 | -0.23 |

## 錯誤

- open-meteo stations jma_msm run 2026-10-25 12Z: HTTP 400: {"reason":"The requested model run is not available. Model: jma_msm, run: 2026-10-25T12:00Z","error":true}
- open-meteo stations jma_msm run 2026-10-26 12Z: HTTP 400: {"error":true,"reason":"The requested model run is not available. Model: jma_msm, run: 2026-10-26T12:00Z"}
- open-meteo stations jma_msm run 2026-11-04 12Z: HTTP 400: {"error":true,"reason":"The requested model run is not available. Model: jma_msm, run: 2026-11-04T12:00Z"}
- open-meteo stations jma_msm run 2026-11-07 12Z: HTTP 400: {"error":true,"reason":"The requested model run is not available. Model: jma_msm, run: 2026-11-07T12:00Z"}
- open-meteo stations jma_msm run 2026-11-08 00Z: HTTP 400: {"error":true,"reason":"The requested model run is not available. Model: jma_msm, run: 2026-11-08T00:00Z"}
- open-meteo stations jma_msm run 2026-11-08 12Z: HTTP 400: {"error":true,"reason":"The requested model run is not available. Model: jma_msm, run: 2026-11-08T12:00Z"}
- open-meteo stations jma_msm run 2026-11-13 12Z: HTTP 400: {"reason":"The requested model run is not available. Model: jma_msm, run: 2026-11-13T12:00Z","error":true}
- open-meteo stations ncep_gfs_seamless run 2026-11-23 12Z: HTTP 400: {"error":true,"reason":"No data is available for this location"}
- open-meteo stations jma_msm run 2026-11-30 12Z: HTTP 400: {"error":true,"reason":"The requested model run is not available. Model: jma_msm, run: 2026-11-30T12:00Z"}
- open-meteo stations jma_msm run 2026-12-02 00Z: HTTP 400: {"reason":"The requested model run is not available. Model: jma_msm, run: 2026-12-02T00:00Z","error":true}
- open-meteo stations jma_msm run 2026-12-02 12Z: HTTP 400: {"error":true,"reason":"The requested model run is not available. Model: jma_msm, run: 2026-12-02T12:00Z"}
