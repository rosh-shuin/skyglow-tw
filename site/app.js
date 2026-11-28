"use strict";
/* 天色預報：預報頁。只讀 data/forecast.json（每小時由 GitHub Actions 產生），沒有任何寫死的示範數字。 */

const NAME = { FIRE_SS: "日落火燒雲", FIRE_SR: "朝燒", SEA: "雲海", GLAZE: "琉璃光" };
const KIND = { FIRE_SS: "fire", FIRE_SR: "fire", SEA: "sea", GLAZE: "glaze" };
const FAMILY = { FIRE: "火燒雲（日出日落）", SEA: "雲海", GLAZE: "琉璃光" };
const FAMILY_KIND = { FIRE: "fire", SEA: "sea", GLAZE: "glaze" };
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
  canvas: "畫布", path: "光路", overhead: "頭頂", clarity: "通透", geom: "幾何",
  layer: "低雲層", top: "雲頂高度", flat: "雲面平整", view: "頭頂視野",
  sea: "雲海", light: "燈光", thickness: "雲層厚度", dark: "天黑程度"
};
const CONF = { high: "高", medium: "中", low: "低" };
const MODEL = {
  ecmwf_ifs025: "ECMWF IFS", ncep_gfs_seamless: "NOAA GFS", dwd_icon_seamless: "DWD ICON", meteoblue: "meteoblue",
  cwa_wrf3: "氣象署 WRF 3 km"
};
let NOTES = {};  // per site: why a record has no observations (forecast.json history_notes)

/* "八里左岸（渡船頭）" → ["八里左岸", "渡船頭"] so the grid label breaks where it reads well */
function nameParts(name) {
  const m = /^(.*?)（(.*)）$/.exec(name || "");
  return m ? [m[1], m[2]] : [name, ""];
}
const ORIGIN = { live: "即時", hindcast: "回推" };
const WEEK = "日一二三四五六";
const TZ = "Asia/Taipei";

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

/* ---------- time helpers: the JSON carries local (+08:00) ISO strings ---------- */
const fmtKey = new Intl.DateTimeFormat("en-CA", {
  timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", hourCycle: "h23"
});
function hourKey(ms) {
  const p = Object.fromEntries(fmtKey.formatToParts(new Date(ms)).map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}-${p.day}T${p.hour}`;
}
function todayKey() { return hourKey(Date.now()).slice(0, 10); }
function hm(iso) { return iso ? iso.slice(11, 16) : "—"; }
function md(dateStr) {
  if (!dateStr) return "";
  const [y, m, d] = dateStr.slice(0, 10).split("-").map(Number);
  return `${m}/${d}（${WEEK[new Date(Date.UTC(y, m - 1, d)).getUTCDay()]}）`;
}
function dayWord(dateStr) {
  const t = todayKey();
  const ms = (s) => Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10));
  const diff = Math.round((ms(dateStr) - ms(t)) / 86400000);
  return diff === 0 ? "今天" : diff === 1 ? "明天" : diff === -1 ? "昨天" : diff === 2 ? "後天" : md(dateStr);
}

/* ---------- values ---------- */
function hasP(it) { return it.p !== null && it.p !== undefined; }
function val(it) { return hasP(it) ? it.p * 100 : it.score; }
function valText(it) { return hasP(it) ? `${Math.round(it.p * 100)}%` : `${Math.round(it.score)}`; }
function unit(it) { return hasP(it) ? "機率" : "指數"; }
function level(v) { return v === null || v === undefined ? 0 : v >= 60 ? 3 : v >= 30 ? 2 : v >= 15 ? 1 : 0; }
function pct(x) { return x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`; }

/* ---------- 色票：the next 24 hours, every site ---------- */
function hourCells(site) {
  const cells = {};
  const put = (key, kind, it) => { (cells[key] = cells[key] || []).push({ kind, it }); };
  for (const it of site.fire || []) put((it.ref || it.start).slice(0, 13), "fire", it);
  for (const it of site.sea || []) put(it.hour, "sea", it);
  for (const it of site.glaze || []) put(it.hour, "glaze", it);
  return cells;
}

function chip(entries, key) {
  const label = entries && entries.length
    ? entries.map((e) => `${NAME[e.it.phenomenon]} ${unit(e.it)} ${valText(e.it)}`).join("，")
    : "這一小時沒有預報的景觀";
  const title = `${md(key)} ${key.slice(11)} 時：${label}`;
  const attrs = (cls) => ({ class: cls, title, role: "img", "aria-label": title });
  if (!entries || !entries.length) return el("span", attrs("chip"));
  const lit = entries.filter((e) => level(val(e.it)) > 0);
  if (!lit.length) return el("span", attrs(`chip faint k-${entries[0].kind}`));  // forecast exists, index under 15
  if (lit.length === 1) return el("span", attrs(`chip l${level(val(lit[0].it))} k-${lit[0].kind}`));
  return el("span", attrs("chip split"), lit.map((e) => el("i", { class: `l${level(val(e.it))} k-${e.kind}` })));
}

function dayKeys(f) {
  const ref = Date.parse(f.issue_time);
  return Array.from({ length: 24 }, (_, i) => hourKey(ref + i * 3600000));
}

function dateLine(dateStr) {
  const w = dayWord(dateStr);
  return w === md(dateStr) ? w : `${w} ${md(dateStr)}`;
}

function swatch(f) {
  const box = document.getElementById("swatch");
  if (!f.sites.length) { box.replaceChildren(); return; }
  const keys = dayKeys(f);
  const segs = [];
  for (const k of keys) {
    const d = k.slice(0, 10);
    if (segs.length && segs[segs.length - 1].d === d) segs[segs.length - 1].n += 1;
    else segs.push({ d, n: 1 });
  }
  const days = el("div", { class: "swatch-days", "aria-hidden": "true" }, segs.map((g) =>
    el("span", { style: `grid-column: span ${g.n}` }, g.n >= 3 ? dateLine(g.d) : "")));
  const axis = el("div", { class: "swatch-axis", "aria-hidden": "true" }, keys.map((k, i) =>
    el("span", { class: i % 3 === 0 ? "tick3" : "" }, k.slice(11))));
  const rows = [];
  rows.push(el("span", {}), el("div", {}, days, axis));
  for (const s of f.sites) {
    const cells = hourCells(s);
    const [main, sub] = nameParts(s.name);
    rows.push(el("a", { class: "swatch-name", href: `#site-${s.site_id}` }, main,
      el("small", {}, `${sub ? `${sub}　` : ""}海拔 ${Math.round(s.elev_m)} m`)));
    rows.push(el("div", { class: "chips" }, keys.map((k) => chip(cells[k], k))));
  }
  const key = el("p", { class: "swatch-key" },
    el("span", {}, "指數", el("span", { class: "steps", "aria-hidden": "true" },
      [1, 2, 3].map((l) => el("i", { class: `l${l} k-fire` }))), "15–30、30–60、60 以上"),
    el("span", {}, el("span", { class: "chip faint k-sea", style: "width:12px;height:12px", "aria-hidden": "true" }), "有預報、指數不到 15"),
    el("span", {}, "日出日落標在太陽事件那一小時"));
  box.replaceChildren(el("div", { class: "swatch-grid" }, rows), key);
}

/* ---------- picks ---------- */
function picks(f) {
  const box = document.getElementById("picks");
  if (!f.sites.length) { box.replaceChildren(el("p", { class: "none" }, "這一輪沒有新的預報（見上方說明）。")); return; }
  const cand = [];
  for (const s of f.sites) {
    for (const it of s.fire || []) cand.push({ v: val(it), it, s, when: it.ref, line: () => [
      el("b", {}, hm(it.ref)), el("span", { class: "nw" }, dayWord(it.date)), el("span", { class: "nw" }, s.name),
      el("span", { class: "nw" }, NAME[it.phenomenon]), el("span", { class: "nw" }, `${unit(it)} ${valText(it)}`),
      el("em", {}, `${it.phenomenon === "FIRE_SS" ? "日落" : "日出"}時刻；最亮約 ${hm(it.peak)}，信心${CONF[it.confidence] || it.confidence}`)] });
    for (const [ph, best] of [["SEA", s.sea_best], ["GLAZE", s.glaze_best]]) {
      if (!best) continue;
      const it = { score: best.score, p: best.p, phenomenon: ph };
      cand.push({ v: val(it), it, s, when: best.start, line: () => [
        el("b", {}, `${hm(best.start)}–${hm(best.end)}`), el("span", { class: "nw" }, dayWord(best.start.slice(0, 10))),
        el("span", { class: "nw" }, s.name), el("span", { class: "nw" }, NAME[ph]), el("span", { class: "nw" }, `${unit(it)} ${valText(it)}`)] });
    }
  }
  const top = cand.filter((c) => c.v >= 30).sort((a, b) => b.v - a.v).slice(0, 3);
  if (!top.length) {
    const best = cand.sort((a, b) => b.v - a.v)[0];
    box.replaceChildren(el("p", { class: "none" }, "接下來 24 小時沒有指數達 30 的時段",
      best ? `；最高是${best.s.name}的${NAME[best.it.phenomenon]}（${valText(best.it)}）。` : "。"));
    return;
  }
  box.replaceChildren(el("ol", {}, top.map((c) => el("li", {},
    el("span", { class: `bar k-${KIND[c.it.phenomenon]}`, "aria-hidden": "true" }),
    el("p", { class: "line" }, c.line())))));
}

/* ---------- site pages ---------- */
function comps(components) {
  const entries = Object.entries(components || {});
  if (!entries.length) return null;
  return el("div", { class: "comp", "aria-label": "指數組成" }, entries.map(([k, v]) => [
    el("span", {}, COMP[k] || k),
    el("span", { class: "track" }, el("span", { class: "fill", style: `display:block;width:${Math.round(Math.max(0, Math.min(1, v ?? 0)) * 100)}%` })),
    el("span", { class: "v" }, v === null || v === undefined ? "—" : Number(v).toFixed(2))]));
}

function fireEvent(it) {
  const edge = it.light_edge_kind === "last" ? "最後光線" : "最早光線";
  const ev = it.phenomenon === "FIRE_SS" ? "日落" : "日出";
  return el("article", { class: "event" },
    el("h3", {}, el("span", { class: "sw fire", "aria-hidden": "true" }), `${NAME[it.phenomenon]}　${dateLine(it.date)}`),
    el("div", { class: "big" },
      el("span", { class: `score-chip l${level(val(it))} k-fire`, role: "img", "aria-label": `${unit(it)} ${valText(it)}` },
        valText(it), el("small", {}, unit(it))),
      el("ul", { class: "facts" },
        el("li", {}, el("span", {}, ev), hm(it.ref)),
        el("li", {}, el("span", {}, "最亮"), `${hm(it.peak)}（${hm(it.peak_lo)}–${hm(it.peak_hi)}）`),
        el("li", {}, el("span", {}, edge), hm(it.light_edge)))),
    el("ul", { class: "facts small" },
      el("li", {}, el("span", {}, "信心"), CONF[it.confidence] || it.confidence),
      el("li", {}, el("span", {}, "模式間差異"), it.spread === null || it.spread === undefined ? "—" : Number(it.spread).toFixed(1)),
      el("li", {}, el("span", {}, "太陽方位"), it.sun_az === null || it.sun_az === undefined ? "—" : `${Math.round(it.sun_az)}°`),
      (it.members || []).length ? el("li", {}, el("span", {}, "模式"), it.members.map((m) => MODEL[m] || m).join("、")) : null,
      (it.background || []).length ? el("li", {}, el("span", {}, "背景比對（不計分）"), it.background.map((m) => MODEL[m] || m).join("、")) : null),
    comps(it.components),
    it.ask_report ? el("p", { class: "ask" }, "這一次最拿不準。如果你在現場，回報結果對校準最有幫助。") : null);
}

function hourly(title, kind, items, best, keys) {
  if (!items || !items.length) return null;
  const head = best
    ? el("em", {}, `最佳 ${dayWord(best.start.slice(0, 10))} ${hm(best.start)}–${hm(best.end)}，${best.p !== null && best.p !== undefined ? `機率 ${Math.round(best.p * 100)}%` : `指數 ${Math.round(best.score)}`}`)
    : el("em", {}, "沒有特別突出的時段");
  const byKey = Object.fromEntries(items.map((it) => [it.hour, it]));
  return el("section", { class: "hours" },
    el("h3", {}, el("span", { class: `sw ${kind}`, "aria-hidden": "true" }), title, head),
    el("div", { class: "hour-row" }, keys.map((k) => {
      const it = byKey[k];
      const tick = k.slice(11);
      if (!it) return el("div", { class: "off" }, el("span", { class: "chip gap", title: `${tick} 時不在${title.slice(0, 3)}的預報時段` }), +tick % 3 === 0 ? tick : "");
      const lv = level(val(it));
      return el("div", {},
        el("span", { class: `chip ${lv ? `l${lv}` : "faint"} k-${kind}`, title: `${it.hour.replace("T", " ")} 時 ${unit(it)} ${valText(it)}，信心${CONF[it.confidence] || it.confidence}` }),
        +tick % 3 === 0 ? tick : "");
    })));
}

function historyBlock(siteId, hist, phenomena) {
  if (!hist) {
    return el("section", { class: "history" }, el("h3", {}, "近 30 天"),
      el("p", { class: "hist-sum" }, "這個觀測點近 30 天沒有預報紀錄。"));
  }
  const today = todayKey();
  const days = [];
  for (let i = 29; i >= 0; i--) {
    const d = new Date(Date.parse(`${today}T12:00:00+08:00`) - i * 86400000);
    days.push(hourKey(d.getTime()).slice(0, 10));
  }
  const blocks = [];
  const fire = hist.fire || [];
  const fireKinds = ["FIRE_SS", "FIRE_SR"].filter((p) => phenomena.includes(p));
  const why = (NOTES[siteId] || {}).fire;
  for (const ph of fireKinds) {
    const byDay = Object.fromEntries(fire.filter((x) => x.ph === ph).map((x) => [x.date, x]));
    if (why && !fire.some((x) => x.ph === ph && x.obs)) blocks.push(el("p", { class: "hist-why" }, `${NAME[ph]}不做機場條件比對：${why}；改等鏡頭判讀或現場回報。`));
    blocks.push(histRow(NAME[ph], "fire", days, (d) => byDay[d] && { v: byDay[d].score, obs: byDay[d].obs,
      tip: `${md(d)} ${NAME[ph]}：指數 ${byDay[d].score ?? "—"}${byDay[d].origin ? `（${ORIGIN[byDay[d].origin] || byDay[d].origin}，提前 ${byDay[d].lead_h} 小時）` : ""}${obsText(byDay[d].obs)}` }));
  }
  for (const ph of ["SEA", "GLAZE"].filter((p) => phenomena.includes(p))) {
    const byDay = Object.fromEntries((hist[ph] || []).map((x) => [x.date, x]));
    blocks.push(histRow(`${NAME[ph]}（每日最高）`, KIND[ph], days, (d) => {
      const x = byDay[d];
      if (!x) return null;
      const obs = x.labeled ? { occurred: x.occurred > 0 ? 1 : 0, hours: x.labeled, hit: x.occurred } : null;
      return { v: x.max, obs, tip: `${md(d)} ${NAME[ph]}：當天最高指數 ${x.max ?? "—"}${x.best_hour ? `（${x.best_hour} 時）` : ""}${obs ? `；觀測 ${x.labeled} 小時中 ${x.occurred} 小時條件符合` : "；沒有觀測"}` };
    }));
  }
  return el("section", { class: "history" }, el("h3", {}, "近 30 天：預報與實際觀測"), blocks,
    el("div", { class: "hist-axis", "aria-hidden": "true" }, el("span", {}, md(days[0])), el("span", {}, md(days[days.length - 1]))),
    el("p", { class: "hist-key" }, el("span", {}, el("i", { class: "yes" }), "觀測到條件符合"),
      el("span", {}, el("i", {}), "觀測到條件不符"), el("span", {}, "沒有圓點＝沒有觀測")));
}

function obsText(obs) {
  if (!obs) return "；沒有觀測";
  return `；${SOURCE[obs.source] || obs.source}：${obs.occurred ? "條件符合" : "條件不符"}${obs.note ? `（${obs.note}）` : ""}`;
}

function histRow(title, kind, days, get) {
  const cols = days.map((d) => {
    const x = get(d);
    if (!x) return el("div", { class: "col", title: `${md(d)}：沒有紀錄` }, el("span", { class: "b", style: "height:2px;background:var(--chip-0)" }), el("span", { class: "dot none" }));
    const h = x.v === null || x.v === undefined ? 2 : Math.max(2, Math.round((x.v / 100) * 40));
    return el("div", { class: "col", title: x.tip },
      el("span", { class: `b l${level(x.v)} k-${kind}`, style: `height:${h}px` }),
      el("span", { class: `dot ${x.obs ? (x.obs.occurred ? "yes" : "") : "none"}` }));
  });
  const scored = days.map(get).filter(Boolean);
  const withObs = scored.filter((x) => x.obs);
  const hiDays = withObs.filter((x) => x.v >= 60);
  const loDays = withObs.filter((x) => x.v !== null && x.v < 30);
  const sum = !scored.length ? "近 30 天沒有紀錄。"
    : `有預報 ${scored.length} 天，其中 ${withObs.length} 天有觀測`
      + (withObs.length ? `；指數 60 以上 ${hiDays.length} 天中 ${hiDays.filter((x) => x.obs.occurred).length} 天條件符合，30 以下 ${loDays.length} 天中 ${loDays.filter((x) => x.obs.occurred).length} 天條件符合。` : "。");
  return el("div", { class: "hist-row" }, el("p", { class: "hist-title" }, title, el("span", {}, sum)),
    el("div", { class: "hist", role: "img", "aria-label": `${title}近 30 天：${sum}` }, cols));
}

function refs(r) {
  if (!r || (!(r.links || []).length && !(r.images || []).length)) return null;
  return el("details", { class: "refs" },
    el("summary", {}, "對照其他預報"),
    el("p", {}, (r.links || []).map((l) => [el("a", { href: l.url, target: "_blank", rel: "noopener" }, l.label), "　"])),
    (r.images || []).map((img) => el("figure", {},
      el("img", { src: img.src, alt: `${img.provider} 氣象圖`, loading: "lazy" }),
      el("figcaption", { class: "meta" }, el("a", { href: img.link, target: "_blank", rel: "noopener" },
        img.provider === "meteoblue" ? "Weather data by meteoblue" : "Meteograms")))));
}

function sitePage(site, hist, keys) {
  const ph = site.phenomena || [];
  return el("section", { class: "site", id: `site-${site.site_id}`, "aria-labelledby": `h-${site.site_id}` },
    el("header", { class: "site-head" },
      el("h2", { id: `h-${site.site_id}` }, site.name),
      el("p", {}, `海拔 ${Math.round(site.elev_m)} m　${ph.map((p) => NAME[p]).join("、")}`)),
    el("div", { class: "site-body" },
      el("div", {},
        (site.fire || []).map(fireEvent),
        hourly("雲海（逐時）", "sea", site.sea, site.sea_best, keys),
        hourly("琉璃光（逐時）", "glaze", site.glaze, site.glaze_best, keys),
        !(site.fire || []).length && !(site.sea || []).length && !(site.glaze || []).length
          ? el("p", { class: "meta" }, "這一輪沒有這個觀測點的預報。") : null,
        refs(site.references)),
      historyBlock(site.site_id, hist, ph)));
}

/* ---------- accuracy ---------- */
function accuracy(f) {
  const box = document.getElementById("accuracy");
  const acc = f.accuracy || {};
  const fams = acc.families || {};
  document.getElementById("acc-intro").textContent = acc.days
    ? `近 ${acc.days} 天，每次用「事件開始前最後一次發布的預報」對照實際觀測。回推＝用當時已發布的模式預報重算，沒有用到事後資料。`
    : "";
  const blocks = [];
  for (const fam of ["FIRE", "SEA", "GLAZE"]) {
    const bySrc = fams[fam] || {};
    for (const [src, s] of Object.entries(bySrc).sort((a, b) => b[1].n - a[1].n)) {
      const rows = [];
      const labels = ["30 以下", "30–60", "60 以上"];
      for (const i of [2, 1, 0]) {
        const b = s.bins[i] || {};
        rows.push(el("dt", {}, `指數 ${labels[i]}`),
          el("dd", {}, el("div", { class: "track" }, el("div", { class: `fill k-${FAMILY_KIND[fam]}`, style: `width:${b.rate === null || b.rate === undefined ? 0 : Math.round(b.rate * 100)}%` }))),
          el("dd", { class: "num", title: b.ci ? `95% 區間 ${pct(b.ci[0])}–${pct(b.ci[1])}` : "" }, b.n ? `${pct(b.rate)}（${b.occurred}/${b.n}）` : "0 次"));
      }
      const origins = Object.entries(s.origins || {}).map(([o, n]) => `${ORIGIN[o] || o} ${n}`).join("、");
      blocks.push(el("article", { class: "acc" },
        el("h3", {}, el("span", { class: `sw ${FAMILY_KIND[fam]}`, "aria-hidden": "true" }), `${FAMILY[fam]}｜${SOURCE[src] || src}`),
        el("p", { class: "def" }, SOURCE_DEF[src] || ""),
        el("dl", {}, rows),
        el("p", { class: "foot" }, `共 ${s.n} 次，其中 ${s.occurred} 次條件符合`,
          s.auc === null || s.auc === undefined ? "" : `；AUC ${Number(s.auc).toFixed(2)}${s.auc_ci ? `（95% 區間 ${Number(s.auc_ci[0]).toFixed(2)}–${Number(s.auc_ci[1]).toFixed(2)}）` : ""}，0.5＝沒有鑑別力、1＝完美`,
          `；${(s.first || "").slice(0, 10)}～${(s.last || "").slice(0, 10)}`, origins ? `（${origins}）` : "")));
    }
  }
  if (!blocks.length) {
    box.replaceChildren(el("p", { class: "acc-empty" },
      "實際觀測比對目前 0 次。比對每小時自動進行，進度與錯誤訊息見",
      el("a", { href: "ops.html#observations" }, "判讀與資料頁"), "。"));
    return;
  }
  box.replaceChildren(el("div", { class: "acc-grid" }, blocks));
}

/* ---------- page ---------- */
function stageText(stages) {
  const done = Object.entries(stages || {}).filter(([, v]) => v === "calibrated").map(([k]) => ({ FIRE: "火燒雲", SEA: "雲海", GLAZE: "琉璃光" }[k] || k));
  return done.length ? `已用觀測校準、改顯示機率的景觀：${done.join("、")}。` : "三種景觀目前都顯示物理條件指數。";
}

function header(f) {
  const when = document.getElementById("when");
  const alert = document.getElementById("alert");
  if (f.issue_time) {
    when.replaceChildren(el("strong", {}, `${md(f.issue_time)} ${hm(f.issue_time)}`), " 發布（台北時間）");
  } else {
    when.textContent = "目前沒有已發布的預報";
  }
  const lr = f.last_run;
  // only when the latest hourly run failed after the forecast on show was issued (partial failures: see ops page)
  const stale = lr && lr.status === "error" && (!f.issue_time || Date.parse(lr.started_at) > Date.parse(f.issue_time));
  if (stale && Object.keys(lr.failed || {}).length) {
    const failed = Object.entries(lr.failed).map(([k, v]) => `${k}：${v}`).join("；");
    alert.textContent = `最近一次每小時執行（${md(lr.started_at)} ${hm(lr.started_at)}）有步驟失敗：${failed}`
      + (f.issue_time ? "。上方顯示的是最近一次成功發布的預報。" : "。");
    alert.hidden = false;
  }
  document.getElementById("stage").textContent = stageText(f.stages);
  if (f.sources && f.sources.meteoblue) {
    document.getElementById("credit").replaceChildren("火燒雲另含 ",
      el("a", { href: "https://www.meteoblue.com/", target: "_blank", rel: "noopener" }, "Weather data by meteoblue"), "。");
  }
}

async function getJson(path) {
  const r = await fetch(`${path}?t=${Date.now()}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`${path}：HTTP ${r.status}`);
  return r.json();
}

async function load() {
  let f;
  try {
    f = await getJson("data/forecast.json");
  } catch (e) {
    document.getElementById("when").textContent = `預報資料讀取失敗（${e.message}）`;
    return;
  }
  f.sites = f.sites || [];
  NOTES = f.history_notes || {};
  header(f);
  swatch(f);
  picks(f);
  const shown = new Set(f.sites.map((s) => s.site_id));
  const keys = f.issue_time ? dayKeys(f) : [];
  const pages = f.sites.map((s) => sitePage(s, (f.history || {})[s.site_id], keys));
  for (const s of f.site_list || []) {  // sites without a forecast this round still show their record
    if (shown.has(s.site_id)) continue;
    pages.push(sitePage({ ...s, fire: [], sea: [], glaze: [] }, (f.history || {})[s.site_id], keys));
  }
  document.getElementById("sites").replaceChildren(...pages);
  accuracy(f);
}

load();
