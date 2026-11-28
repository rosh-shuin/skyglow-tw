"use strict";

const PHEN = { FIRE_SS: "日落火燒雲", FIRE_SR: "朝燒", SEA: "雲海", GLAZE: "琉璃光" };
const FAMILY = { FIRE: "火燒雲", SEA: "雲海", GLAZE: "琉璃光" };
const COMP = {
  canvas: "畫布", path: "光路", overhead: "頭頂", clarity: "通透", geom: "幾何",
  layer: "低雲層", top: "雲頂高度", flat: "雲面平整", view: "頭頂視野",
  sea: "雲海", light: "燈光", thickness: "雲層厚度", dark: "天黑程度"
};
const CONF = { high: "高", medium: "中", low: "低" };
const MODEL = {
  ecmwf_ifs025: "ECMWF IFS", ncep_gfs_seamless: "NOAA GFS", dwd_icon_seamless: "DWD ICON", meteoblue: "meteoblue"
};
const BASE = {
  system_index: "本系統物理指數", persistence: "持續性（昨天有沒有）", "rule:canvas_x_low": "簡單規則（中高雲×低雲少）"
};
const WEEK = "日一二三四五六";
const SRC = { report: "人工回報", webcam: "火燒雲影像判讀", webcam_sea: "雲海影像判讀", webcam_glaze: "琉璃光影像判讀" };
const JSTAT = {
  learned: "已學會", "learned, below accuracy bar": "已訓練，準確度未達門檻", "waiting for checked windows": "等待人工確認樣本"
};

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function hm(iso) {
  return iso ? iso.slice(11, 16) : "—";
}

function md(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  const wd = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
  return `${m}/${d}（${WEEK[wd]}）`;
}

function hasP(item) {
  return item.p !== null && item.p !== undefined;
}

function value(item) {
  return hasP(item) ? item.p * 100 : item.score;
}

function valueText(item) {
  return hasP(item) ? `${Math.round(item.p * 100)}%` : `${Math.round(item.score)}`;
}

function level(v) {
  return v >= 60 ? "hi" : v >= 30 ? "mid" : "lo";
}

function fmt(v, digits = 3) {
  return v === null || v === undefined ? "—" : Number(v).toFixed(digits);
}

function bars(components) {
  return el("div", { class: "bars" }, Object.entries(components || {}).map(([k, v]) =>
    el("div", { class: "bar" },
      el("span", { class: "bar-name" }, COMP[k] || k),
      el("span", { class: "bar-track" },
        el("span", { class: "bar-fill", style: `width:${Math.round(Math.max(0, Math.min(1, v ?? 0)) * 100)}%` })),
      el("span", { class: "bar-val" }, v === null || v === undefined ? "—" : Number(v).toFixed(2)))));
}

function fireCard(item) {
  const v = value(item);
  const edge = item.light_edge_kind === "last" ? "最後光線" : "最早光線";
  const event = item.phenomenon === "FIRE_SS" ? "日落" : "日出";
  return el("article", { class: `card ${level(v)}` },
    el("header", {},
      el("h4", {}, `${item.label} ${md(item.date)}`),
      el("span", { class: "badge" }, hasP(item) ? "機率 " : "指數 ", valueText(item))),
    el("p", { class: "times" },
      `${event} ${hm(item.ref)}・峰值 ${hm(item.peak)}（${hm(item.peak_lo)}–${hm(item.peak_hi)}）・${edge} ${hm(item.light_edge)}`),
    el("p", { class: "meta" },
      `信心 ${CONF[item.confidence] || item.confidence}・模式差 ${fmt(item.spread, 1)}・太陽方位 ${fmt(item.sun_az, 0)}°・提前 ${fmt(item.lead_h, 1)} 小時`),
    (item.members || []).length
      ? el("p", { class: "meta" }, `成員：${item.members.map((m) => MODEL[m] || m).join("・")}`)
      : null,
    bars(item.components),
    item.ask_report ? el("p", { class: "ask" }, "這一窗預測最不確定，若你在現場，回報結果最有幫助。") : null);
}

function strip(title, items, best) {
  if (!items || !items.length) return null;
  const head = best
    ? `最佳 ${md(best.start)} ${hm(best.start)}–${hm(best.end)}（${Math.round(best.score)}）`
    : "未見明顯時段";
  return el("section", { class: "strip" },
    el("h4", {}, title, el("span", { class: "best" }, head)),
    el("div", { class: "cells" }, items.map((it) => {
      const v = Math.max(0, Math.min(1, value(it) / 100));
      return el("div", {
        class: v >= 0.5 ? "cell dark" : "cell",
        style: `--v:${v.toFixed(3)}`,
        title: `${it.hour.replace("T", " ")} 時 ${it.label} ${valueText(it)}・信心${CONF[it.confidence] || it.confidence}`
      },
      el("span", { class: "cell-h" }, it.hour.slice(11)),
      el("span", { class: "cell-v" }, valueText(it)));
    })));
}

function refs(r) {
  if (!r || (!(r.links || []).length && !(r.images || []).length)) return null;
  return el("details", { class: "refs" },
    el("summary", {}, "對照其他預報"),
    el("p", { class: "links" }, (r.links || []).map((l) =>
      el("a", { href: l.url, target: "_blank", rel: "noopener" }, l.label))),
    (r.images || []).map((img) => el("figure", {},
      el("img", { src: img.src, alt: `${img.provider} 氣象圖`, loading: "lazy" }),
      el("figcaption", {}, img.provider === "meteoblue"
        ? el("a", { href: img.link, target: "_blank", rel: "noopener" }, "Weather data by meteoblue")
        : el("a", { href: img.link, target: "_blank", rel: "noopener" }, "Meteograms")))));
}

function siteCard(site) {
  return el("section", { class: "site" },
    el("h3", {}, site.name, el("span", { class: "elev" }, `海拔 ${Math.round(site.elev_m)} m`)),
    site.fire.map(fireCard),
    strip("雲海（逐時）", site.sea, site.sea_best),
    strip("琉璃光（逐時）", site.glaze, site.glaze_best),
    refs(site.references));
}

function pct(v) {
  return v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`;
}

function eventTable(m) {
  const rows = [];
  for (const ph of ["FIRE_SS", "FIRE_SR", "SEA", "GLAZE"]) {
    const g = (m.rollup || {})[ph] || {};
    for (const [key, name] of [["live", "即時・機率"], ["index", "即時・指數"], ["index@hindcast", "歷史重播・指數"]]) {
      const s = g[key] && g[key].all;
      if (!s || !s.events) continue;
      const b = s.events.best || {};
      const v = s.events.value || {};
      rows.push(el("tr", {},
        el("td", {}, PHEN[ph]), el("td", {}, name), el("td", {}, s.n_windows), el("td", {}, s.n_pos),
        el("td", {}, b.threshold == null ? "—" : key === "live" ? pct(b.threshold) : Math.round(b.threshold * 100)),
        el("td", {}, pct(b.pod)), el("td", {}, pct(b.far)), el("td", {}, fmt(b.csi, 2)), el("td", {}, fmt(b.pss, 2)),
        el("td", {}, fmt(v["0.1"] && v["0.1"].value, 2)), el("td", {}, fmt(v["0.3"] && v["0.3"].value, 2)),
        el("td", {}, s.timing && s.timing.n ? `${pct(s.timing.hit_rate)}（${s.timing.n}）` : "—")));
    }
  }
  if (!rows.length) return el("p", { class: "meta" }, "事件式驗證：尚無可用標註。");
  return el("div", { class: "scroll" }, el("table", { class: "metrics left2 wide" },
    el("thead", {}, el("tr", {}, ["現象", "對象", "事件數", "發生", "最佳門檻", "命中率", "誤報率", "CSI", "PSS",
      "價值 α=0.1", "價值 α=0.3", "峰值 ±10 分"].map((t) => el("th", {}, t)))),
    el("tbody", {}, rows)));
}

function baselineTable(m) {
  const rows = [];
  for (const [ph, res] of Object.entries(m.baselines || {})) {
    for (const [name, s] of Object.entries(res)) {
      const label = BASE[name] || (name.startsWith("member:") ? `單一模式 ${MODEL[name.slice(7)] || name.slice(7)}` : name);
      rows.push(el("tr", {}, el("td", {}, PHEN[ph] || ph), el("td", {}, label), el("td", {}, s.n),
        el("td", {}, fmt(s.auc, 3)), el("td", {}, fmt(s.brier, 3)), el("td", {}, fmt(s.best && s.best.pss, 2))));
    }
  }
  if (!rows.length) return null;
  return el("details", {}, el("summary", {}, "與基準方法比較（近 90 天）"),
    el("div", { class: "scroll" }, el("table", { class: "metrics left2" },
      el("thead", {}, el("tr", {}, ["現象", "方法", "樣本", "AUC", "Brier", "最佳 PSS"].map((t) => el("th", {}, t)))),
      el("tbody", {}, rows))),
    el("p", { class: "meta" }, "Brier 只對機率有意義；指數類（÷100）的 Brier 僅供參考，比較排序能力請看 AUC 與 PSS。"));
}

function sourceView(m) {
  const d = m.data_sources || {};
  const items = Object.entries(d.forecast || {}).map(([k, v]) => el("li", {},
    `${MODEL[k] || k}：${v.usable ? "可用" : "停用"}`,
    v.usable && v.profile_levels ? `（剖面層 ${v.profile_levels.join("/")} hPa）` : "",
    !v.usable && v.error ? `（${v.error}）` : ""));
  const mb = d.meteoblue || {};
  items.push(el("li", {}, `meteoblue：${mb.configured === false ? "未設定金鑰" : mb.ok ? "可用" : mb.skipped ? "本輪未檢查" : mb.error || "—"}`));
  items.push(el("li", {}, `空氣品質（CAMS）：${d.air_quality ? (d.air_quality.ok ? "可用" : d.air_quality.error) : "—"}`));
  const sr = d.single_runs || {};
  items.push(el("li", {}, `歷史重播（Single Runs API）：${!sr.checked ? "未檢查" : sr.ok ? (sr.date_range ? "可用" : "可用（不接受日期範圍，改抓整個 run）") : sr.error || "不可用"}`));
  const o = m.predictions_by_origin || {};
  const origin = Object.entries(o).map(([k, v]) =>
    `${k === "live" ? "即時" : k === "hindcast" ? "歷史重播" : k} ${v.issues} 次發布（${(v.first || "").slice(0, 10)}～${(v.last || "").slice(0, 10)}）`);
  return el("details", {}, el("summary", {}, `資料來源檢查（${d.checked_at ? d.checked_at.slice(0, 16).replace("T", " ") : "—"}）`),
    el("ul", {}, items), origin.length ? el("p", { class: "meta" }, `預測紀錄：${origin.join("；")}`) : null);
}

function imageryView(m) {
  const im = m.imagery || {};
  const cams = (im.cameras || []).filter((c) => c.active);
  const by = ((m.labels || {}).agreement || {}).by_source || {};
  const allowed = new Set((m.labels || {}).allowed_sources || []);
  const camRows = cams.map((c) => el("tr", {},
    el("td", {}, c.id), el("td", {}, c.site_id || "—"),
    el("td", {}, (c.use || []).map((u) => PHEN[u] || u).join("、")),
    el("td", {}, `${c.ok_24h}/${c.ok_24h + c.errors_24h}`),
    el("td", {}, c.last_ok ? c.last_ok.slice(5, 16).replace("T", " ") : "—")));
  const judges = [];
  for (const [fam, byCam] of Object.entries(im.judges || {})) {
    for (const [cam, s] of Object.entries(byCam)) {
      judges.push(el("li", {}, `${FAMILY[fam] || fam}・${cam}：${JSTAT[s.status] || s.status}（已確認 ${s.n} 窗、其中發生 ${s.n_pos}`,
        s.cv_acc == null ? "" : `；交叉驗證準確率 ${Math.round(s.cv_acc * 100)}%`, "）"));
    }
  }
  const agree = Object.entries(by).map(([src, v]) => el("li", {},
    `${SRC[src] || src}：`, v.rate == null ? "尚無人工比對" : `與人工一致 ${Math.round(v.rate * 100)}%（${v.n} 窗）`,
    allowed.has(src) ? "，已納入驗證" : "，尚未納入驗證"));
  const lr = im.list_refresh;
  const errs = cams.filter((c) => c.last_error).map((c) => el("li", {}, `${c.id}：${c.last_error}`));
  return el("details", {}, el("summary", {}, `影像判讀（啟用鏡頭 ${cams.length}）`),
    cams.length ? el("div", { class: "scroll" }, el("table", { class: "metrics left2" },
      el("thead", {}, el("tr", {}, ["鏡頭", "地點", "用途", "24 小時成功/嘗試", "最後成功"].map((t) => el("th", {}, t)))),
      el("tbody", {}, camRows))) : el("p", { class: "meta" }, "尚未啟用任何鏡頭。"),
    agree.length ? el("ul", {}, agree) : null,
    judges.length ? el("ul", {}, judges) : el("p", { class: "meta" }, "判讀器尚未訓練：需要每個鏡頭至少 20 個人工確認過的時窗。"),
    errs.length ? el("details", {}, el("summary", {}, "最近錯誤"), el("ul", {}, errs)) : null,
    lr ? el("p", { class: "meta" }, lr.ok ? `公路局鏡頭清單：${lr.cameras_in_list} 支${(lr.missing || []).length ? `；清單中已找不到：${lr.missing.join("、")}` : ""}` : `公路局鏡頭清單更新失敗：${lr.error}`) : null,
    el("p", { class: "meta" }, "影像來源：交通部公路局即時影像（政府資料開放授權條款第 1 版）。影像只在本機判讀，不公開。"));
}

function stageText(stages) {
  const done = Object.entries(stages || {}).filter(([, v]) => v === "calibrated").map(([k]) => FAMILY[k] || k);
  if (!done.length) return "目前四種景觀都顯示物理指數（0–100），尚未用實際觀測校準，不代表發生機率。";
  return `已用觀測校準、顯示為機率：${done.join("、")}；其餘仍顯示物理指數。`;
}

function metricsView(m) {
  const box = document.getElementById("metrics-body");
  const h = m.health || {};
  const lab = m.labels || {};
  const ag = lab.agreement || {};
  const rows = ["FIRE_SS", "FIRE_SR", "SEA", "GLAZE"].map((ph) => {
    const g = (m.rollup || {})[ph] || {};
    const pick = g.live && g.live.all ? ["機率", g.live.all] : g.index && g.index.all ? ["指數/100", g.index.all] : null;
    if (!pick) return el("tr", {}, el("td", {}, PHEN[ph]), el("td", { colspan: 7, class: "empty" }, "尚無可用標註"));
    const s = pick[1];
    return el("tr", {}, el("td", {}, PHEN[ph]), el("td", {}, pick[0]), el("td", {}, s.n_windows), el("td", {}, s.n_pos),
      el("td", {}, fmt(s.brier)), el("td", {}, fmt(s.bss)), el("td", {}, fmt(s.auc)), el("td", {}, fmt(s.ece)));
  });
  const po = m.positive_only || {};
  const parts = [
    el("p", {}, `近 7 天每小時管線成功率：${h.hourly_success_7d == null ? "—" : Math.round(h.hourly_success_7d * 100) + "%"}（${h.ok_hours_7d ?? 0}/${h.expected_hours_7d ?? 0} 小時）`),
    el("p", {}, `近 24 小時 Open-Meteo 加權呼叫：${m.budget ? m.budget.weighted_calls_24h : "—"} / ${m.budget ? m.budget.limit_per_day : "—"}`),
    el("p", {}, `納入驗證的標註來源：${(lab.allowed_sources || []).map((x) => SRC[x] || x).join("、") || "—"}${ag.trust_unvalidated_judges ? "（已設定信任未驗證的影像判讀）" : ""}`),
    el("div", { class: "scroll" }, el("table", { class: "metrics left2" },
      el("thead", {}, el("tr", {}, ["現象", "評估對象", "事件數", "發生", "Brier", "BSS", "AUC", "ECE"].map((t) => el("th", {}, t)))),
      el("tbody", {}, rows))),
    el("p", { class: "meta" }, "近 30 天滾動驗證；BSS 以同地點同月份的發生率為基準，大於 0 才代表勝過氣候值。"),
    el("h3", { class: "sub-h" }, "有沒有發生：事件式回測"),
    eventTable(m),
    el("p", { class: "meta" }, "最佳門檻取 PSS（命中率－誤報機率）最高者。「價值」是相對經濟價值：α 為出門成本與錯過損失之比，1 為完美預報、0 為不比只看氣候值好、負值代表照著做反而吃虧。歷史重播用當時已發布的模式預報重算，沒有用到事後資料。"),
    po.n ? el("p", {}, `只有「有發生」紀錄的照片／回報（${po.n} 筆）：實際發生那天的預測分數，平均排在同地點前後 30 天的第 ${Math.round(po.mean_percentile * 100)} 百分位；${pct(po.share_above_median)} 高於中位數（50% 等於沒有鑑別力）。`) : null,
    baselineTable(m),
    sourceView(m),
    imageryView(m)
  ];
  if ((m.review || []).length) {
    parts.push(el("details", {}, el("summary", {}, `待人工確認（${m.review.length}）`),
      el("ul", {}, m.review.map((r) => el("li", {}, `${r.site} ${PHEN[r.phenomenon] || r.phenomenon} ${r.target_key}：${r.reason}`)))));
  }
  if ((m.notes || []).length) {
    parts.push(el("details", {}, el("summary", {}, "系統訊息"), el("ul", {}, m.notes.map((n) => el("li", {}, n)))));
  }
  box.replaceChildren(...parts.filter(Boolean));
}

async function getJson(path) {
  const r = await fetch(`${path}?t=${Date.now()}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`${path} ${r.status}`);
  return r.json();
}

async function load() {
  try {
    const f = await getJson("data/forecast.json");
    const issued = f.issue_time ? f.issue_time.replace("T", " ").slice(0, 16) : "—";
    document.getElementById("meta").textContent = `發布 ${issued}（台北時間）・物理模型 ${f.physics_version || "—"}`;
    document.getElementById("stage").textContent = stageText(f.stages);
    if (f.sources && f.sources.meteoblue) {
      document.getElementById("credit").replaceChildren("火燒雲集成另含 ",
        el("a", { href: "https://www.meteoblue.com/", target: "_blank", rel: "noopener" }, "Weather data by meteoblue"),
        "（非商業免費 API）。");
    }
    const sites = f.sites.map(siteCard);
    document.getElementById("sites").replaceChildren(...(sites.length ? sites : [el("p", { class: "meta" }, "目前沒有預測。")]));
  } catch (e) {
    document.getElementById("meta").textContent = `預測資料載入失敗：${e.message}`;
  }
  try {
    metricsView(await getJson("data/metrics.json"));
  } catch (e) {
    document.getElementById("metrics-body").textContent = `驗證資料載入失敗：${e.message}`;
  }
}

load();
