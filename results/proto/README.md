# As-of lead-time prototype (2026-12-06)

Target: the station-pair cloud-sea condition (lower CWA station in cloud, upper station clear), computed for every
site and clock hour from the observations the hourly job stored (`proto/hourly_labels.py`; 30 spots, 3,950 site-hours,
217 positive, 2026-11-22 to 12-06).

Model (`proto/lead_model3.py`): logistic regression per lead (1–12 h) on site climatology + current observations
(+ recent trend) + ICON and ECMWF forecasts from archived runs that were already published at the issue time
(publication lag 5.1 h and 8.0 h). Leave-one-day-out cross-validation; 95 % intervals from a day bootstrap.

- `v3_all.json`: all 30 spots. `v3_excl.json`: without the three spots whose lower station is in cloud in over 30 %
  of hours (雲洞山莊, 日月潭水社壩, 日月潭水社碼頭), which hold 69 % of the positives.
- `bss_*` = Brier skill against each spot's own rate in the training days (0 = no better than that).
