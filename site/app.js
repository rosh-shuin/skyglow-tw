"use strict";
/* 天色預報：總覽與四個景觀頁。只讀 data/overview.json 與 data/<景觀>.json（每小時由 GitHub Actions 產生），
   沒有任何寫死的示範數字。頁面種類寫在 <body data-page="…">。 */

const NAME = { FIRE_SR: "日出火燒雲", FIRE_SS: "日落火燒雲", SEA: "日出雲海", GLAZE: "琉璃光" };
const KIND = { FIRE_SR: "fire", FIRE_SS: "fire", SEA: "sea", GLAZE: "glaze" };
const FAMILY_OF = { FIRE_SR: "FIRE", FIRE_SS: "FIRE", SEA: "SEA", GLAZE: "GLAZE" };
const FAMILY = { FIRE: "火燒雲（日出日落）", SEA: "雲海", GLAZE: "琉璃光" };
const SOURCE = {
  report: "人工回報", webcam: "鏡頭判讀", webcam_sea: "鏡頭判讀", webcam_glaze: "鏡頭判讀",
  obs_metar: "機場觀測", obs_station: "測站觀測"
};
const SOURCE_DEF = {
  report: "到場的人回報有看到。",
  webcam: "已和人工回報比對過、準確度達標的鏡頭判讀。",
  webcam_sea: "已和人工回報比對過、準確度達標的鏡頭判讀。",
  webcam_glaze: "已和人工回報比對過、準確度達標的鏡頭判讀。",
  obs_metar: "條件符合＝太陽事件前後 45 分鐘內，附近機場觀測到高雲 3/8–7/8、觀測點高度的雲不超過 4/8、沒有降水。只說明雲況，不代表一定燒得紅。",
  obs_station: "條件符合＝觀測點下方的氣象站在雲裡（濕度 ≥96% 或起霧）、上方的站在雲外（濕度 ≤85%），也就是雲頂夾在兩站之間。"
};
const COMP = {
  canvas: "畫布", path: "光路", overhead: "頭頂", clarity: "通透", geom: "地形",
  layer: "低雲層", top: "雲頂高度", flat: "雲面平整", view: "頭頂視野",
  sea: "雲海", light: "燈光", thickness: "雲層厚度", dark: "天黑程度"
};
const CONF = { high: "高", medium: "中", low: "低" };
const MODEL = {
  ecmwf_ifs025: "ECMWF IFS", ncep_gfs_seamless: "NOAA GFS", dwd_icon_seamless: "DWD ICON", meteoblue: "meteoblue",
  cwa_wrf3: "氣象署 WRF 3 km"
};
const ORIGIN = { live: "即時", hindcast: "回推" };
const TYPE = { mountain: "山區", coast: "海邊", inland: "平地" };
const WEEK = "日一二三四五六";
const TZ = "Asia/Taipei";
const STALE_MIN = 90;

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "style") node.setAttribute("style", v);
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

/* ---------- time: the JSON carries local (+08:00) ISO strings ---------- */
const fmtDay = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" });
function todayKey() { return fmtDay.format(new Date()); }
function hm(iso) { return iso ? iso.slice(11, 16) : "—"; }
function md(dateStr) {
  if (!dateStr) return "";
  const [y, m, d] = dateStr.slice(0, 10).split("-").map(Number);
  return `${m}/${d}（${WEEK[new Date(Date.UTC(y, m - 1, d)).getUTCDay()]}）`;
}
function dayWord(dateStr) {
  const t = todayKey();
  const [y, m, d] = t.split("-").map(Number);
  const tomorrow = fmtDay.format(new Date(Date.UTC(y, m - 1, d + 1, 4)));
  const yesterday = fmtDay.format(new Date(Date.UTC(y, m - 1, d - 1, 4)));
  if (dateStr === t) return "今天";
  if (dateStr === tomorrow) return "明天";
  if (dateStr === yesterday) return "昨天";
  return md(dateStr);
}

/* ---------- values ---------- */
function hasP(it) { return it && it.p !== null && it.p !== undefined; }
function val(it) { return !it ? null : hasP(it) ? it.p * 100 : it.score; }
function valText(it) { return !it ? "—" : hasP(it) ? `${Math.round(it.p * 100)}%` : `${Math.round(it.score)}`; }
function unit(it) { return hasP(it) ? "機率" : "指數"; }
function level(v) { return v === null || v === undefined ? 0 : v >= 60 ? 3 : v >= 30 ? 2 : v >= 15 ? 1 : 0; }
function pct(x) { return x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`; }
function n0(x) { return x === null || x === undefined ? "—" : Math.round(x); }

function chip(it, kind, label) {
  const v = val(it);
  const lv = level(v);
  return el("span", { class: `score-chip sm l${lv} k-${kind}`, role: "img", "aria-label": `${label || ""}${unit(it)} ${valText(it)}` },
    valText(it));
}

function comps(components) {
  const entries = Object.entries(components || {});
  if (!entries.length) return null;
  return el("div", { class: "comp", "aria-label": "指數組成" }, entries.map(([k, v]) => [
    el("span", {}, COMP[k] || k),
    el("span", { class: "track" }, el("span", { class: "fill", style: `display:block;width:${Math.round(Math.max(0, Math.min(1, v ?? 0)) * 100)}%` })),
    el("span", { class: "v" }, v === null || v === undefined ? "—" : Number(v).toFixed(2))]));
}

function members(it) {
  const out = [];
  if ((it.members || []).length) out.push(el("li", {}, el("span", {}, "模式"), it.members.map((m) => MODEL[m] || m).join("、")));
  if ((it.background || []).length) out.push(el("li", {}, el("span", {}, "背景比對（不計分）"), it.background.map((m) => MODEL[m] || m).join("、")));
  out.push(el("li", {}, el("span", {}, "信心"), CONF[it.confidence] || it.confidence || "—"));
  if (it.spread !== null && it.spread !== undefined) out.push(el("li", {}, el("span", {}, "模式間差異"), Number(it.spread).toFixed(1)));
  return out;
}

/* ---------- header, menu, staleness ---------- */
function header(d) {
  const when = document.getElementById("when");
  const alert = document.getElementById("alert");
  const page = document.body.dataset.page;
  for (const a of document.querySelectorAll(".menu a[data-key]")) {
    if (a.dataset.key === page) a.setAttribute("aria-current", "page");
  }
  if (d.issue_time) {
    const age = (Date.now() - Date.parse(d.issue_time)) / 60000;
    when.replaceChildren(...[el("strong", {}, `${md(d.issue_time)} ${hm(d.issue_time)}`), " 發布（台北時間）",
      age > STALE_MIN ? el("span", { class: "stale" }, `　已經 ${Math.round(age / 60)} 小時沒有更新`) : null]
      .filter(Boolean));
  } else {
    when.textContent = "目前沒有已發布的預報";
  }
  const lr = d.last_run;
  const stale = lr && lr.status === "error" && (!d.issue_time || Date.parse(lr.started_at) > Date.parse(d.issue_time));
  if (stale && Object.keys(lr.failed || {}).length) {
    const failed = Object.entries(lr.failed).map(([k, v]) => `${k}：${v}`).join("；");
    alert.textContent = `最近一次每小時執行（${md(lr.started_at)} ${hm(lr.started_at)}）有步驟失敗：${failed}`
      + (d.issue_time ? "。下面顯示的是最近一次成功發布的預報。" : "。");
    alert.hidden = false;
  }
  const done = Object.entries(d.stages || {}).filter(([, v]) => v === "calibrated").map(([k]) => FAMILY[k] || k);
  document.getElementById("stage").textContent = done.length
    ? `已用觀測校準、改顯示機率的景觀：${done.join("、")}。` : "四種景觀目前都顯示物理條件指數（還沒有足夠的觀測做機率校準）。";
  if (d.sources && d.sources.meteoblue) {
    document.getElementById("credit").replaceChildren("火燒雲另含 ",
      el("a", { href: "https://www.meteoblue.com/", target: "_blank", rel: "noopener" }, "Weather data by meteoblue"), "。");
  }
}

document.addEventListener("click", (e) => {  // close the menu when clicking elsewhere
  const menu = document.querySelector(".menu details");
  if (menu && menu.open && !menu.contains(e.target)) menu.open = false;
});
document.addEventListener("keydown", (e) => {
  const menu = document.querySelector(".menu details");
  if (e.key === "Escape" && menu && menu.open) { menu.open = false; menu.querySelector("summary").focus(); }
});

/* ---------- overview ---------- */
function topLine(ph, x) {
  const when = ph === "FIRE_SR" || ph === "FIRE_SS"
    ? `${dayWord(x.start.slice(0, 10))} ${hm(x.peak || x.start)}`
    : `${dayWord(x.start.slice(0, 10))} ${hm(x.start)} 起`;
  return el("li", {},
    chip(x, KIND[ph]),
    el("span", { class: "nm" }, x.name, el("small", {}, x.region)),
    el("span", { class: "tm" }, when));
}

function overview(d) {
  const main = document.getElementById("main");
  const panels = ["FIRE_SR", "FIRE_SS", "SEA", "GLAZE"].map((ph) => {
    const p = (d.phenomena || {})[ph] || { top: [], spots: 0, forecast: 0 };
    const top = (p.top || []).slice(0, 5);
    return el("section", { class: `panel k-${KIND[ph]}` },
      el("h2", {}, el("a", { href: p.page || "#" }, NAME[ph])),
      top.length
        ? el("ol", { class: "top" }, top.map((x) => topLine(ph, x)))
        : el("p", { class: "none" }, "這一輪沒有這個景觀的預報。"),
      el("p", { class: "more" }, el("a", { href: p.page || "#" }, `全部 ${p.spots} 個攝影點`),
        p.forecast < p.spots ? el("span", { class: "meta" }, `（有預報 ${p.forecast} 個）`) : null));
  });
  main.replaceChildren(
    el("p", { class: "intro" }, "各景觀接下來 24 小時指數最高的五個攝影點。指數 60 以上很有機會、30–60 有機會、15 以下不太可能。"),
    el("div", { class: "panels" }, panels),
    keyBlock());
}

function keyBlock() {
  const steps = (kind) => el("span", { class: "steps" }, [1, 2, 3].map((l) => el("i", { class: `l${l} k-${kind}` })));
  return el("p", { class: "swatch-key" },
    el("span", {}, steps("fire"), "火燒雲"), el("span", {}, steps("sea"), "雲海"), el("span", {}, steps("glaze"), "琉璃光"),
    el("span", {}, "色塊由淺到深：指數 15、30、60 以上"));
}

/* ---------- phenomenon pages ---------- */
function fireCells(sp, kind) {
  const ws = sp.windows || [];
  if (!ws.length) return [el("span", { class: "nofc" }, sp.active ? "24 小時內沒有這個事件" : "地形資料還沒算好")];
  return ws.map((w) => el("span", { class: "win" }, chip(w, kind, `${dayWord(w.date)} `),
    el("span", { class: "wt" }, dayWord(w.date), el("small", {}, `最亮 ${hm(w.peak)}`))));
}

/* ---------- short-range cloud-sea probability (skyglow.nowcast) ---------- */
let NC = null;   // the page's nowcast block: model, per-lead checks
function ncLead(lead) { return NC && NC.leads ? NC.leads[String(lead)] : null; }
function pctNc(x) {   // small probabilities matter here: one decimal under 10 %
  if (x === null || x === undefined) return "—";
  return x < 0.1 ? `${(Math.round(x * 1000) / 10).toFixed(1)}%` : `${Math.round(x * 100)}%`;
}
function ncBandText(b) { return `${Math.round(b.lo * 100)}–${Math.round(b.hi * 100)}%`; }
function ncBand(lead, p) {   // how the shown number did before: same lead, same probability band
  const m = ncLead(lead);
  if (!m || !m.bins || !m.bins.length) return "這個提前量還沒有驗證";
  const b = m.bins.find((x) => p >= x.lo && (p < x.hi || x.hi >= 1));
  if (!b) return "這個提前量還沒有驗證";
  if (!b.n) return `過去這個提前量沒有給過 ${ncBandText(b)}`;
  return `過去這個提前量給 ${ncBandText(b)} 的 ${b.n} 次，實際有雲海 ${b.k} 次`;
}
function ncBandShort(lead, p) {
  const m = ncLead(lead);
  const b = m && m.bins ? m.bins.find((x) => p >= x.lo && (p < x.hi || x.hi >= 1)) : null;
  if (!b) return "還沒有驗證";
  if (!b.n) return `${ncBandText(b)} 過去沒給過`;
  return `${ncBandText(b)} 的 ${b.n} 次裡 ${b.k} 次有`;
}
function ncBasis(x) { return x.basis === "clim" ? "平常機率" : "模型"; }
function ncLevel(p) { return p === null || p === undefined ? 0 : p >= 0.6 ? 3 : p >= 0.3 ? 2 : p >= 0.15 ? 1 : 0; }
function ncWindowText(page) {   // the hours each page cares about (skyglow.nowcast.hours)
  if (page === "GLAZE") return "日落到日出";
  const sp = (NC && NC.sea_span_h) || [-1, 2];
  const part = (x) => (x < 0 ? `日出前 ${-x} 小時` : x > 0 ? `日出後 ${x} 小時` : "日出");
  return `${part(Number(sp[0]))}到${part(Number(sp[1]))}`;
}
function ncFirstRun(xs) {   // the nearest stretch of consecutive hours: the coming sunrise, or tonight
  const out = [];
  for (const x of xs) {
    if (out.length && x.ts - out[out.length - 1].ts > 3600) break;
    out.push(x);
  }
  return out;
}
function ncSummary(sp, kind) {
  const xs = ncFirstRun(sp.nowcast || []);
  if (!xs.length) return null;
  const best = xs.reduce((a, x) => (x.p > a.p ? x : a), xs[0]);
  const what = NC && NC.page === "GLAZE" ? "日落到日出" : "日出時段";
  return el("span", { class: "nc-sum", title: `提前 ${best.lead} 小時；${ncBasis(best)}；${ncBand(best.lead, best.p)}` },
    el("span", { class: `chip l${ncLevel(best.p)} k-${kind}` }), `${what}雲海機率最高 `,
    el("strong", {}, pctNc(best.p)),
    `（${dayWord(best.start.slice(0, 10))} ${hm(best.start)}${best.basis === "clim" ? "，平常機率" : ""}）`);
}

function hourCells(sp, kind) {
  const days = sp.days || [];
  if (!days.length) return [el("span", { class: "nofc" }, sp.active ? "24 小時內沒有預報時段" : "地形資料還沒算好")];
  const day = days[0];
  return [el("span", { class: "hrs" },
    el("span", { class: "dl" }, dayWord(day.date)),
    day.hours.map((h) => el("span", { class: "hr" },
      el("span", { class: `chip l${level(val(h))} k-${kind}`, title: `${h.hour.replace("T", " ")} 時 ${unit(h)} ${valText(h)}` }),
      el("small", {}, h.hour.slice(11))))), ncSummary(sp, kind)];
}

function ncDetail(sp, ph) {
  const xs = sp.nowcast || [];
  if (!NC || !NC.available) return null;
  const win = ncWindowText(ph);
  if (!xs.length) return el("p", { class: "meta" }, `短時雲海機率：這一輪沒有這個點${win}的機率（缺衛星或模式資料）。`);
  const kind = KIND[ph];
  return el("article", { class: "event nc" },
    el("h4", {}, `${win}每小時：腳下有雲海的機率`, el("em", {}, `　${hm(NC.issue)} 用當時已有的資料算`)),
    el("div", { class: "hour-row" }, xs.map((x) => el("div", {
      class: x.basis === "clim" ? "clim" : null,
      title: `${hm(x.start)} 機率 ${pctNc(x.p)}（${ncBasis(x)}）；提前 ${x.lead} 小時；${ncBand(x.lead, x.p)}` },
    el("span", { class: `chip l${ncLevel(x.p)} k-${kind}` }), hm(x.start).slice(0, 2)))),
    el("div", { class: "scroll" }, el("table", { class: "t" },
      el("thead", {}, el("tr", {}, el("th", {}, "時刻"), el("th", {}, "機率"), el("th", { class: "l" }, "這個提前量過去的命中"))),
      el("tbody", {}, xs.map((x) => el("tr", { title: `提前 ${x.lead} 小時；${ncBasis(x)}；${ncBand(x.lead, x.p)}` },
        el("td", {}, `${dayWord(x.start.slice(0, 10))} ${hm(x.start)}`, el("small", {}, ` +${x.lead}h`)),
        el("td", {}, pctNc(x.p), x.basis === "clim" ? el("small", {}, " 平常") : null),
        el("td", { class: "l" }, ncBandShort(x.lead, x.p))))))),
    el("p", { class: "meta" }, `只列${win}的鐘點，驗證也只算這些鐘點。`,
      "「平常」：這個提前量的模型還沒有明顯勝過「這個點、這個時段平常的機率」，或答案太少還不能驗證，所以顯示平常機率。",
      "「0–2% 的 300 次裡 1 次有」：同一個提前量、給 0–2% 的時候，驗證時共 300 次，其中 1 次真的有雲海。"));
}

function detail(sp, ph) {
  const kind = KIND[ph];
  const blocks = [];
  if (ph === "FIRE_SR" || ph === "FIRE_SS") {
    for (const w of sp.windows || []) {
      const edge = ph === "FIRE_SS" ? "最後光線" : "最早光線";
      blocks.push(el("article", { class: "event" },
        el("h4", {}, `${dayWord(w.date)}　${ph === "FIRE_SS" ? "日落" : "日出"} ${hm(w.ref)}`),
        el("ul", { class: "facts" },
          el("li", {}, el("span", {}, unit(w)), valText(w)),
          el("li", {}, el("span", {}, "最亮"), `${hm(w.peak)}（${hm(w.peak_lo)}–${hm(w.peak_hi)}）`),
          el("li", {}, el("span", {}, edge), hm(w.light_edge)),
          el("li", {}, el("span", {}, "太陽方位"), w.sun_az === null || w.sun_az === undefined ? "—" : `${Math.round(w.sun_az)}°`),
          w.horizon_deg_at_sun === null || w.horizon_deg_at_sun === undefined ? null
            : el("li", {}, el("span", {}, "該方向地形仰角"), `${Number(w.horizon_deg_at_sun).toFixed(1)}°`)),
        el("ul", { class: "facts small" }, members(w)),
        comps(w.components)));
    }
  } else {
    const nc = ncDetail(sp, ph);
    if (nc) blocks.push(nc);
    for (const day of sp.days || []) {
      const b = day.best;
      blocks.push(el("article", { class: "event" },
        el("h4", {}, `${dayWord(day.date)}${ph === "GLAZE" ? " 晚上" : " 日出前後"}`,
          b ? el("em", {}, `　最佳 ${hm(b.start)}–${hm(b.end)}，${b.p !== null && b.p !== undefined ? `機率 ${Math.round(b.p * 100)}%` : `指數 ${Math.round(b.score)}`}`) : null),
        el("div", { class: "hour-row" }, day.hours.map((h) => el("div", {},
          el("span", { class: `chip l${level(val(h))} k-${kind}`, title: `${h.hour.replace("T", " ")} 時 ${unit(h)} ${valText(h)}` }),
          h.hour.slice(11)))),
        day.hours.length ? el("ul", { class: "facts small" }, members(day.hours[0])) : null,
        day.hours.length ? comps((day.hours.reduce((a, h) => (h.score > a.score ? h : a), day.hours[0])).components) : null));
    }
  }
  const hist = sp.history || [];
  if (hist.length) {
    const fire = ph === "FIRE_SR" || ph === "FIRE_SS";
    const cols = hist.map((x) => {
      const v = fire ? x.score : x.max;
      const obs = fire ? x.obs : (x.labeled ? { occurred: x.occurred > 0 ? 1 : 0 } : null);
      return el("div", { class: "col", title: `${x.date}：${v === null || v === undefined ? "沒有預報" : `指數 ${Math.round(v)}`}${obs ? (obs.occurred ? "，條件符合" : "，條件不符") : ""}` },
        el("span", { class: `b l${level(v)} k-${kind}`, style: `height:${v === null || v === undefined ? 2 : Math.max(2, Math.round(v * 0.46))}px` }),
        el("span", { class: `dot ${obs ? (obs.occurred ? "yes" : "") : "none"}` }));
    });
    blocks.push(el("section", { class: "history" },
      el("h4", {}, "近 14 天：預報與實際"),
      el("div", { class: "hist" }, cols),
      el("p", { class: "hist-key" }, el("span", {}, el("i", { class: "yes" }), "觀測到條件符合"), el("span", {}, el("i", {}), "觀測到條件不符"), el("span", {}, "沒有點＝沒有觀測"))));
  }
  const facts = [
    sp.elev_m === null || sp.elev_m === undefined ? null : el("li", {}, el("span", {}, "海拔"), `${Math.round(sp.elev_m)} m`),
    sp.type ? el("li", {}, el("span", {}, "地形"), TYPE[sp.type] || sp.type) : null,
    ph === "GLAZE" && sp.light_index !== null && sp.light_index !== undefined ? el("li", {}, el("span", {}, "下方燈光指數"), Number(sp.light_index).toFixed(2)) : null,
    el("li", {}, el("span", {}, "座標"), `${sp.lat.toFixed(3)}, ${sp.lon.toFixed(3)}`)];
  blocks.push(el("ul", { class: "facts small" }, facts),
    el("p", { class: "links" }, (sp.links || []).map((l) => el("a", { href: l.url, target: "_blank", rel: "noopener" }, l.label))));
  return el("div", { class: "spot-detail" }, blocks);
}

function spotRow(sp, ph) {
  const kind = KIND[ph];
  const cells = ph === "FIRE_SR" || ph === "FIRE_SS" ? fireCells(sp, kind) : hourCells(sp, kind);
  return el("li", { class: "spot" },
    el("details", {},
      el("summary", {},
        el("span", { class: "rk" }, sp.rank),
        el("span", { class: "nm" }, sp.name,
          el("small", {}, sp.elev_m === null || sp.elev_m === undefined ? "" : `${Math.round(sp.elev_m)} m`)),
        el("span", { class: "fc" }, cells)),
      detail(sp, ph)));
}

function phenomenon(d) {
  const ph = d.phenomenon;
  NC = d.nowcast || null;
  const main = document.getElementById("main");
  const nav = el("ul", { class: "region-nav" }, (d.regions || []).map((r) =>
    el("li", {}, el("a", { href: `#r-${r.region}` }, r.region, el("small", {}, r.spots.length)))));
  const regions = (d.regions || []).map((r) => el("section", { class: "region", id: `r-${r.region}` },
    el("h2", { class: "region-h" }, r.region),
    r.spots.length ? el("ol", { class: "spots" }, r.spots.map((sp) => spotRow(sp, ph)))
      : el("p", { class: "meta" }, "這個分區沒有攝影點。")));
  const missing = (d.no_terrain || []).length
    ? el("p", { class: "meta" }, `地形資料還沒算好、這一輪沒有預報：${d.no_terrain.join("、")}`) : null;
  main.replaceChildren(...[nav, keyBlock(), missing, ...regions, nowcastSection(d, ph), accuracySection(d, ph)].filter(Boolean));
}

/* ---------- short-range probability: how it is made and how each lead did ---------- */
function nowcastSection(d, ph) {
  const n = d.nowcast;
  if (!n) return null;
  const head = el("h2", { class: "section-h" }, "短時雲海機率（每小時更新）");
  if (!n.available) {
    return el("section", { class: "accuracy nc" }, head,
      el("p", { class: "meta" }, "模型還在累積資料，訓練好之前這裡不顯示機率。每晚自動重新訓練。"));
  }
  const t = n.thresholds || {};
  const tr = n.truth || {};
  const pt = n.page_truth || {};
  const pr = n.pairs || {};
  const win = ncWindowText(ph);
  const leads = Object.entries(n.leads || {});
  const modelLeads = leads.filter(([, m]) => m.use === "model").map(([h]) => `${h}`);
  const few = leads.length && leads.every(([, m]) => m.why === "few");
  const minPos = n.gate_min_pos ?? 10;
  const num = (x, k) => (x === null || x === undefined ? "—" : Number(x).toFixed(k));
  const shownAs = (m) => (m.use === "model" ? "模型" : m.why === "few" ? "平常（答案太少）" : "平常機率");
  const rows = leads.map(([h, m]) => el("tr", {},
    el("td", {}, `${h} 小時`), el("td", {}, shownAs(m)),
    el("td", {}, `${m.days ?? "—"} / ${m.n ?? 0}`), el("td", {}, m.pos ?? 0),
    el("td", {}, m.why === "few" ? "—" : num(m.bss, 2)),
    el("td", {}, m.bss_range ? `${num(m.bss_range[0], 2)} ～ ${num(m.bss_range[1], 2)}` : "—"),
    el("td", {}, m.why === "few" ? "—" : `${num(m.auc, 2)} / ${num(m.auc_clim, 2)}`),
    el("td", {}, m.why === "few" ? "—" : m.said ?? 0), el("td", {}, m.said && m.why !== "few" ? pct(m.hit) : "—"),
    el("td", {}, m.why === "few" ? "—" : pct(m.caught))));
  const untrusted = (pr.untrusted || []).map((x) => `${x.name}（${pct(x.wet)} 的小時下方站都在「雲裡」）`);
  const q = Math.round((n.gate_q ?? 0.1) * 100);
  const status = few
    ? `${win}的鐘點，過去有答案的只有 ${pt.n ?? "—"} 個點次、其中 ${pt.positive ?? 0} 個有雲海，少於 ${minPos} 個還不能驗證，每個提前量都顯示平常機率。`
    : modelLeads.length
      ? `只算${win}：${leads.length} 個提前量裡，用模型的是 ${modelLeads.join("、")} 小時；其餘顯示平常機率。`
      : `只算${win}：${leads.length} 個提前量都還沒有明顯勝過平常機率，全部顯示平常機率。`;
  return el("section", { class: "accuracy nc" }, head,
    el("p", { class: "meta" }, status,
      few ? "" : `這一頁的點、${win}的鐘點：${pt.n ?? "—"} 個點次有答案，${pt.positive ?? 0} 個有雲海。`,
      "資料變多後每晚重新訓練、重新判斷。"),
    el("p", { class: "meta" },
      `每個點${win}、每小時「腳下有雲海」的機率（最多提前 24 小時）。輸入只用發布當下已有的資料：上下測站現況與最近幾小時的變化、`,
      `Himawari-9 衛星雲頂（上空有沒有高雲、腳下看不看得到雲）、當時已發布的 ${MODEL[n.nwp_model] || n.nwp_model || ""} 預報，`,
      `以及這個點、這個時段平常的機率。模型只從日出時段和日落到日出的鐘點學（白天不學），每個提前量各一個邏輯迴歸；`,
      `平常機率以外的輸入都加上懲罰，懲罰大小在訓練資料裡再做一次分段交叉驗證來挑（取和最佳值差不到一個標準誤、最保守的那個），`,
      `資料少時模型會自己貼近平常機率。`),
    el("p", { class: "meta" },
      `「有雲海」的判定：有人工回報或鏡頭判讀的時段用它們；其餘用上下測站——下方站濕度 ≥ ${t.down_rh}%、上方站 ≤ ${t.up_rh}%、`,
      `相差至少 ${t.rh_gap} 個百分點。下方站超過 ${Math.round((t.chronic || 0) * 100)}% 的小時都在「雲裡」的那組測站不拿來當答案`,
      untrusted.length ? `：${untrusted.join("、")}` : "", "。"),
    el("p", { class: "meta" },
      `資料期間 ${(n.period || [])[0] ? md(n.period[0]) : "—"}～${(n.period || [])[1] ? md(n.period[1]) : "—"}，其中 ${n.days} 天有答案；`,
      `學習用的鐘點有 ${tr.learn ?? "—"} 個點次，${tr.learn_positive ?? "—"} 個有雲海（答案 ${tr.station || 0} 筆來自測站、${tr.camera || 0} 筆鏡頭、${tr.human || 0} 筆人工）。`,
      `驗證只算這一頁的點、${win}的鐘點，全部來自「模型沒看過的日子」：有答案的日子切成 ${n.folds} 段，每段用其餘幾段訓練的模型來算。`,
      `一個提前量要「明顯勝過平常機率」才用模型：至少 ${minPos} 個有雲海的答案可以對照，把驗證的日子重抽 ${n.boot || 1000} 次、`,
      `至少 ${100 - q}% 的情況 Brier 技術分數大於 0，而且技術分數至少 ${num(n.gate_min ?? 0.02, 2)}（差太少等於沒有差）。`,
      `${n.trained_at ? `最近一次訓練 ${md(n.trained_at)} ${hm(n.trained_at)}。` : ""}`),
    few ? null : el("div", { class: "scroll" }, el("table", { class: "t" },
      el("thead", {}, el("tr", {}, el("th", {}, "提前"), el("th", {}, "顯示"), el("th", {}, "驗證 天／次"), el("th", {}, "實際有雲海"),
        el("th", {}, "Brier 技術分數"), el("th", {}, `重抽 ${q}–${100 - q}% 範圍`), el("th", {}, "AUC 模型／平常"),
        el("th", {}, `模型說會有（≥${Math.round((t.hit_p || 0.5) * 100)}%）`), el("th", {}, "命中率"), el("th", {}, "抓到率"))),
      el("tbody", {}, rows))),
    few ? null : el("p", { class: "meta" }, "Brier 技術分數：模型和「只看這個點、這個時段平常的機率」相比，誤差少了幾成；0＝沒有比較好，負數＝更差。",
      "AUC：0.5＝沒有鑑別力、1＝完美。命中率：模型說會有時，實際真的有的比例。抓到率：實際有雲海的時段，模型事先說會有的比例。",
      "每小時機率旁的「過去的命中」是同一個提前量、同一個機率區間在驗證時給過幾次、實際有幾次。樣本少的時候這些數字會大幅變動。"));
}

/* ---------- accuracy ---------- */
function accuracySection(d, ph) {
  const fam = FAMILY_OF[ph];
  const acc = d.accuracy || {};
  const bySrc = (acc.families || {})[fam] || {};
  const blocks = [];
  for (const [src, s] of Object.entries(bySrc).sort((a, b) => b[1].n - a[1].n)) {
    const rows = [];
    const labels = ["30 以下", "30–60", "60 以上"];
    for (const i of [2, 1, 0]) {
      const b = s.bins[i] || {};
      rows.push(el("dt", {}, `指數 ${labels[i]}`),
        el("dd", {}, el("div", { class: "track" }, el("div", { class: `fill k-${KIND[ph]}`, style: `width:${b.rate === null || b.rate === undefined ? 0 : Math.round(b.rate * 100)}%` }))),
        el("dd", { class: "num", title: b.ci ? `95% 區間 ${pct(b.ci[0])}–${pct(b.ci[1])}` : "" }, b.n ? `${pct(b.rate)}（${b.occurred}/${b.n}）` : "0 次"));
    }
    const origins = Object.entries(s.origins || {}).map(([o, n]) => `${ORIGIN[o] || o} ${n}`).join("、");
    blocks.push(el("article", { class: "acc" },
      el("h3", {}, `${FAMILY[fam]}｜${SOURCE[src] || src}`),
      el("p", { class: "def" }, SOURCE_DEF[src] || ""),
      el("dl", {}, rows),
      el("p", { class: "foot" }, `共 ${s.n} 次，其中 ${s.occurred} 次條件符合`,
        s.auc === null || s.auc === undefined ? "" : `；AUC ${Number(s.auc).toFixed(2)}${s.auc_ci ? `（95% 區間 ${Number(s.auc_ci[0]).toFixed(2)}–${Number(s.auc_ci[1]).toFixed(2)}）` : ""}，0.5＝沒有鑑別力、1＝完美`,
        `；${(s.first || "").slice(0, 10)}～${(s.last || "").slice(0, 10)}`, origins ? `（${origins}）` : "")));
  }
  return el("section", { class: "accuracy" },
    el("h2", { class: "section-h" }, "準不準"),
    el("p", { class: "meta" }, acc.days
      ? `近 ${acc.days} 天，每次用「事件開始前最後一次發布的預報」對照實際觀測（全台所有攝影點合計，火燒雲的日出日落一起算）。回推＝用當時已發布的模式預報重算，沒有用到事後資料。` : ""),
    blocks.length ? el("div", { class: "acc-grid" }, blocks)
      : el("p", { class: "acc-empty" }, "這個景觀的實際觀測比對目前 0 次。比對每小時自動進行，進度見",
        el("a", { href: "ops.html#observations" }, "判讀與資料頁"), "。"));
}

/* ---------- load ---------- */
async function getJson(path) {
  const r = await fetch(`${path}?t=${Date.now()}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`${path}：HTTP ${r.status}`);
  return r.json();
}

async function load() {
  const page = document.body.dataset.page || "overview";
  let d;
  try {
    d = await getJson(page === "overview" ? "data/overview.json" : `data/${page}.json`);
  } catch (e) {
    document.getElementById("when").textContent = `預報資料讀取失敗（${e.message}）`;
    return;
  }
  header(d);
  if (page === "overview") overview(d);
  else phenomenon(d);
}

load();
