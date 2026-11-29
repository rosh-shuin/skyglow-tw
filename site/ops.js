"use strict";
/* 判讀與資料頁：系統狀態、實際觀測標註、準確度、模型與校準、背景資料、鏡頭、抽查。
   只讀 data/*.json（每小時由 GitHub Actions 產生）。網頁不能寫入 repository：按鈕會開一個預先填好的 GitHub issue，
   由 intake 工作流程（只接受 repo 擁有者）寫回 labels/reports.csv 或 config/cameras_approved.json。 */

(() => {
  const P = { FIRE_SS: "日落火燒雲", FIRE_SR: "朝燒", SEA: "雲海", GLAZE: "琉璃光" };
  const FAM = { FIRE: "火燒雲", SEA: "雲海", GLAZE: "琉璃光" };
  const SRC = {
    report: "人工回報", webcam: "火燒雲鏡頭判讀", webcam_sea: "雲海鏡頭判讀", webcam_glaze: "琉璃光鏡頭判讀",
    obs_metar: "機場觀測（METAR）", obs_station: "氣象署測站"
  };
  const MODEL = {
    ecmwf_ifs025: "ECMWF IFS", ncep_gfs_seamless: "NOAA GFS", dwd_icon_seamless: "DWD ICON", meteoblue: "meteoblue",
    cwa_wrf3: "氣象署 WRF 3 km"
  };
  const ROLE = { near: "最近", up: "同高度以上", down: "山下", up_m: "有人站・上", down_m: "有人站・下" };
  const ORIGIN = { live: "即時", hindcast: "回推" };
  const NO_REPO = (action, fmt) => `這份頁面是在本機產生的，沒有 GitHub repo 位址，所以按鈕不能用。請在 GitHub Pages 上的版本操作，`
    + `或在 repo 開一個標題為 [skyglow] ${action} 的 issue（${fmt}）。`;
  const RUN_KIND = { hourly: "每小時", nightly: "每晚", backfill: "回溯與學習" };
  const RUN_STATUS = { ok: "成功", partial: "部分步驟失敗", error: "失敗", running: "執行中" };
  const STEP = {
    preflight: "事前檢查", windows: "事件窗", ingest: "下載預報", score: "計分", capture_plan: "擷取排程",
    references: "參考圖", label: "標註", obs_labels: "觀測標註", evaluate: "驗證", export: "輸出網頁", cameras: "鏡頭",
    judges: "影像判讀", review_sheet: "抽查表", physics: "物理參數", metrics: "指標", baselines: "基準比較",
    positive_only: "正例排名", drift: "分數偏移", review: "抽查", prune: "清理", backup: "備份"
  };
  const BASE = {
    system_index: "本系統物理指數", persistence: "持續性（前一天的結果）", "rule:canvas_x_low": "簡單規則（中高雲 × 低雲少）"
  };
  const JSTAT = {
    learned: "已學會", "learned, below accuracy bar": "已訓練，準確度未達門檻", "waiting for checked windows": "等待人工確認樣本"
  };
  const GRADES = [["", "看不出來"], ["0", "沒發生"], ["1", "弱"], ["2", "明顯"], ["3", "強"]];
  const HEADER = "site_id,phenomenon,date,hour,grade,peak_time,positive_only,annotator,note";
  const KEY_STORE = "skyglow_view_key";
  const SLOT = { first: "開始", peak: "最亮", last: "最後" };
  let viewKey = null;
  let siteName = {};

  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : String(v));
    }
    for (const c of kids.flat(Infinity)) {
      if (c === null || c === undefined || c === false) continue;
      n.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return n;
  }
  const fmt = (v, d = 3) => (v === null || v === undefined ? "—" : Number(v).toFixed(d));
  const pct = (v) => (v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`);
  const t16 = (iso) => (iso ? iso.slice(0, 16).replace("T", " ") : "—");
  const sn = (id) => siteName[id] || id;
  const table = (heads, rows) => {
    const first = rows[0] && rows[0].children ? Array.from(rows[0].children) : [];
    const left = (i) => i === 0 || (first[i] && (first[i].classList.contains("l") || first[i].classList.contains("wrap")));
    return h("div", { class: "scroll" }, h("table", { class: "t" },
      h("thead", {}, h("tr", {}, heads.map((t, i) => h("th", { class: left(i) ? "l" : null }, t)))), h("tbody", {}, rows)));
  };
  const kv = (pairs) => h("dl", { class: "kv" }, pairs.filter(Boolean).map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));

  async function json(path) {
    const r = await fetch(`${path}?t=${Date.now()}`, { cache: "no-store" });
    if (!r.ok) throw new Error(`${path}：HTTP ${r.status}`);
    return r.json();
  }

  /* ---------------- encrypted thumbnails ---------------- */
  function store(get, value) {
    try {
      if (get) return localStorage.getItem(KEY_STORE) || sessionStorage.getItem(KEY_STORE);
      if (value === null) { localStorage.removeItem(KEY_STORE); sessionStorage.removeItem(KEY_STORE); return null; }
      (value.remember ? localStorage : sessionStorage).setItem(KEY_STORE, value.pass);
    } catch (e) { /* storage blocked: the key lives only in this page */ }
    return null;
  }
  function b64(s) {
    const bin = atob(s);
    const u = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
    return u;
  }
  async function derive(pass, salt, iterations) {
    const enc = new TextEncoder();
    const base = await crypto.subtle.importKey("raw", enc.encode(pass), "PBKDF2", false, ["deriveKey"]);
    return crypto.subtle.deriveKey({ name: "PBKDF2", salt: enc.encode(salt), iterations, hash: "SHA-256" }, base,
      { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
  }
  async function decrypt(key, bytes) {
    const u = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    return crypto.subtle.decrypt({ name: "AES-GCM", iv: u.slice(4, 16), additionalData: u.slice(0, 4) }, key, u.slice(16));
  }
  async function unlock(im, pass) {
    const key = await derive(pass, im.key_salt, im.key_iterations);
    const text = new TextDecoder().decode(await decrypt(key, b64(im.key_check)));
    if (text !== "skyglow-view-key-ok") throw new Error("bad key");
    return key;
  }
  async function imgFrom(bytesPromise) {
    try {
      const plain = await decrypt(viewKey, await bytesPromise);
      return h("img", { alt: "", src: URL.createObjectURL(new Blob([plain], { type: "image/jpeg" })) });
    } catch (e) {
      return h("span", { class: "meta" }, "（這張縮圖解不開）");
    }
  }
  function thumbRow(thumbs) {
    if (!viewKey || !thumbs || !thumbs.length) return null;
    const row = h("div", { class: "thumbs" });
    for (const t of thumbs) {
      const fig = h("figure", {}, h("figcaption", {}, `${SLOT[t.slot] || t.slot} ${t.time}`));
      row.append(fig);
      imgFrom(fetch(`data/${t.file}`).then((r) => r.arrayBuffer())).then((img) => fig.prepend(img));
    }
    return row;
  }
  function issueUrl(repo, title, body) {
    return `${repo.url}/issues/new?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}`;
  }
  function keyBox(im, rerender) {
    if (!im.thumbs_enabled) {
      return h("p", { class: "meta" }, "沒有設定檢視密碼（SKYGLOW_VIEW_KEY），系統不保留任何影像，鏡頭只留判讀數字。");
    }
    if (viewKey) {
      return h("p", { class: "meta" }, "縮圖已用你的密碼在這台裝置解開。",
        h("button", { type: "button", class: "link", onclick: () => { viewKey = null; store(false, null); rerender(); } }, "忘記密碼"));
    }
    const input = h("input", { type: "password", autocomplete: "current-password", placeholder: "檢視密碼", "aria-label": "檢視密碼" });
    const keep = h("input", { type: "checkbox" });
    const msg = h("span", { class: "meta" });
    const go = async () => {
      msg.textContent = "驗證中";
      const pass = input.value.trim();  // the workflows strip SKYGLOW_VIEW_KEY the same way
      try {
        viewKey = await unlock(im, pass);
        store(false, { pass, remember: keep.checked });
        rerender();
      } catch (e) {
        msg.textContent = "密碼不對。";
      }
    };
    return h("div", { class: "keybox" }, input, h("label", { class: "meta" }, keep, " 記住在這台裝置"),
      h("button", { type: "button", onclick: go }, "顯示縮圖"), msg);
  }

  /* ---------------- 系統狀態 ---------------- */
  const KIND_NAME = { site_p: "剖面點", site_f: "地面點", path: "光路", aq: "氣溶膠", preflight: "事前檢查",
    hc_site_p: "重播剖面點", hc_site_f: "重播地面點", hc_path: "重播光路", meteoblue: "meteoblue", cwa_wrf: "氣象署 WRF" };
  function terrainLine(t) {
    if (!t || !t.at) return null;
    const src = t.sources || {};
    const light = src.light || {};
    return ["地形與燈光", `${t.computed ? "這一輪重算" : "沿用"}（${t16(t.computed_at_local)}）：海拔與地平線取自 AWS Terrain Tiles`
      + `${src.tiles_fetched ? `（${src.tiles_fetched} 張圖磚）` : ""}；城市燈光取自 NASA ${light.layer || "VIIRS Black Marble"} ${light.time || ""}`
      + (light.error ? `（失敗：${light.error}，琉璃光這一輪不計分）` : "")
      + (t.sites != null ? `；有地形資料的座標 ${t.sites} 個` : "")
      + (t.errors && Object.keys(t.errors).length ? `；讀不到的 ${Object.keys(t.errors).length} 個（不預報，6 小時後重試）：${Object.keys(t.errors).slice(0, 6).join("、")}` : "")];
  }
  function replayLine(r) {
    if (!r || !r.at) return null;
    const done = (r.days || []).filter((d) => d.predictions != null).map((d) => d.date.slice(5));
    return ["歷史重播", `${t16(r.at_local)}：${done.length ? `重播 ${done.join("、")}` : "這一輪沒有重播"}，還剩 ${r.pending ?? "?"} 天`
      + (r.sites != null ? `（有機場可比對的攝影點 ${r.sites} 個）` : "") + (r.stopped ? `；額度保留給即時預報，暫停：${r.stopped}` : "")
      + (r.error ? `；錯誤：${r.error}` : "")];
  }
  function backfillView(b) {
    if (!b || !b.started) return null;
    const rp = b.replay || {}, qa = b.quota_after || {}, ol = b.outlook || {};
    const labs = b.labels_added || {};
    const rows = (rp.added || []).map((d) => h("tr", {}, h("td", {}, d.date), h("td", {}, d.spots ?? ""), h("td", {}, d.windows ?? ""),
      h("td", {}, d.predictions ?? ""), h("td", {}, (labs[d.date] || {}).obs_metar || 0), h("td", {}, d.weight ?? "")));
    const wb = (b.weights_before || {}).weights || {}, wa = (b.weights_after || {}).weights || {};
    const wl = ["dwd_icon_seamless", "ecmwf_ifs025", "ncep_gfs_seamless"].filter((m) => m in wa)
      .map((m) => `${MODEL[m] || m} ${(wb[m] ?? 1).toFixed(2)}→${wa[m].toFixed(2)}`).join("、");
    return [
      h("h3", {}, `回溯與學習（最近一次：${t16(b.started)}）`),
      kv([
        ["範圍", (rp.range || []).length ? `${rp.range[0]}～${rp.range[1]}（${b.days_back} 天，有機場可比對的日出日落地點 ${rp.spots ?? "?"} 個）` : "—"],
        ["這次新增", (rp.added || []).length ? `${rp.added.length} 天：${rp.added.map((d) => d.date.slice(5)).join("、")}` : "沒有"],
        ["整天都已在資料庫、跳過", `${rp.already ?? 0} 天` + (rp.partial ? `；另有 ${rp.partial} 天只缺部分地點，只補缺的地點` : "")],
        ["用掉的免費額度", `${rp.weight ?? 0} 次加權呼叫`],
        ["額度還剩（24 小時滾動）", `本專案上限內 ${qa.left_24h_cap ?? "?"}、免費版 10,000 內 ${qa.left_24h_free ?? "?"}；回溯現在還能用 ${qa.replay_room_now ?? "?"}，每天約 ${qa.replay_per_day ?? "?"}`],
        ["還缺", ol.days_missing ? `${ol.days_missing} 天，依每天要抓的點數共需 ${Math.round(ol.weight_needed)} 次加權呼叫；若每天用滿回溯額度，約 ${ol.days_to_finish ?? "?"} 天補完` : "範圍內都已補齊"],
        ol.next_day ? ["下一天", `${ol.next_day.date}（${ol.next_day.missing} 個地點，需 ${ol.next_day.weight}）` + (ol.next_at ? `，最早 ${t16(ol.next_at)} 可以補` : "")] : null,
        rp.stopped ? ["停下原因", rp.stopped] : null,
        wl ? ["模式權重", wl] : null
      ]),
      rows.length ? table(["日期", "地點", "事件窗", "預報", "機場標註", "加權呼叫"], rows) : null,
      (b.notes || []).length ? h("ul", {}, b.notes.map((n) => h("li", { class: "meta" }, n))) : null
    ];
  }
  const REPORT_STATUS = { ok: "成功", partial: "部分失敗", failed: "失敗", skipped: "略過" };
  const REPORT_ORDER = ["hourly", "capture", "intake", "discover", "backfill", "test"];
  const dur = (s) => (s == null ? "—" : s >= 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s} 秒`);
  const n1 = (v) => (v == null ? "—" : Number(v).toLocaleString("zh-TW", { maximumFractionDigits: 1 }));
  function reportsView(rep) {
    const wfs = (rep && rep.workflows) || {};
    const blocks = REPORT_ORDER.filter((k) => (wfs[k] || []).length).map((k) => {
      const r = wfs[k][0];
      const c = r.counts || {};
      const om = r.openmeteo || {};
      const nx = om.next_24h || {};
      const used = om.used_run_total ?? (r.used || {}).openmeteo ?? 0;
      const fails = (r.results || []).filter((x) => x.status === "failed");
      const skips = (r.results || []).filter((x) => x.status === "skipped");
      const line = (x) => h("li", {}, `${x.target}${x.detail ? `：${x.detail}` : ""}`);
      return h("details", { class: "report" },
        h("summary", {}, `${r.title}｜${t16(r.finished)}｜${REPORT_STATUS[r.status] || r.status}（成功 ${c.ok || 0}、失敗 ${c.failed || 0}、略過 ${c.skipped || 0}）`),
        h("h4", {}, "本輪目標"), h("ul", {}, (r.goals || []).map((g) => h("li", {}, g))),
        fails.length ? [h("h4", {}, "失敗"), h("ul", {}, fails.map(line))] : null,
        skips.length ? [h("h4", {}, "略過"), h("ul", {}, skips.map(line))] : null,
        h("h4", {}, "消耗的額度"),
        h("p", { class: "meta" }, [`Open-Meteo ${n1(used)} 次加權呼叫`, r.github_used != null ? `GitHub API 約 ${r.github_used} 次` : null,
          r.seconds != null ? `GitHub Actions ${dur(r.seconds)}（公開 repo 不計費）` : null].filter(Boolean).join("；")),
        h("h4", {}, "預計剩下的額度"),
        om.used_24h != null ? h("p", { class: "meta" }, `Open-Meteo 過去 24 小時已用 ${n1(om.used_24h)}：本專案上限內剩 ${n1(om.left_24h_cap)}、`
          + `免費版內剩 ${n1(om.left_24h_free)}；照過去 24 小時的用量，未來 24 小時預計剩約 ${n1(nx.left_cap)}（本專案）／${n1(nx.left_free)}（免費版）`
          + (om.snapshot ? `（${t16(om.as_of)} 的快照）` : "")) : h("p", { class: "meta" }, "Open-Meteo：沒有額度資料"),
        r.github ? h("p", { class: "meta" }, `GitHub API 這一小時剩 ${r.github.remaining} / ${r.github.limit}`) : null,
        r.run_url ? h("p", {}, h("a", { href: r.run_url, target: "_blank", rel: "noopener" }, "GitHub 上這一輪的完整報告")) : null);
    });
    return [h("p", { class: "meta" }, "每個工作流程跑完都會寫一份報告（目標、成功與失敗、消耗與剩下的額度），完整版在 GitHub 該次執行的 Summary。這裡列各工作流程最近一次。"),
      blocks.length ? blocks : h("p", { class: "meta" }, "還沒有報告：各工作流程跑完一次後出現。")];
  }
  function lagLine(l) {
    if (!l || !l.lag_h) return null;
    return ["模式發布延遲（實測）", Object.entries(l.lag_h).map(([k, v]) => `${k} ${v} 小時`).join("、")];
  }
  function statusView(m, f) {
    const hl = m.health || {};
    const runs = (hl.recent_runs || []).map((r) => {
      const steps = r.steps || {};
      const failed = Object.entries(steps).filter(([, v]) => v && v.ok === false).map(([k, v]) => `${STEP[k] || k}：${v.error}`);
      const slow = Object.entries(steps).filter(([, v]) => v && v.s >= 30).map(([k, v]) => `${STEP[k] || k} ${Math.round(v.s)} 秒`);
      return h("tr", {}, h("td", {}, t16(r.started_at)), h("td", { class: "l" }, RUN_KIND[r.kind] || r.kind), h("td", { class: "l" }, RUN_STATUS[r.status] || r.status),
        h("td", { class: "wrap" }, [failed.join("；"), slow.length ? `（較久：${slow.join("、")}）` : ""].join(" ").trim() || "—"));
    });
    const d = m.data_sources || {};
    const src = Object.entries(d.forecast || {}).map(([k, v]) => h("li", {}, `${MODEL[k] || k}：`,
      v.usable ? `可用${v.profile_levels ? `（剖面層 ${v.profile_levels.join("/")} hPa）` : ""}` : `停用（${v.error || "原因未記錄"}）`));
    const mb = d.meteoblue || {};
    src.push(h("li", {}, `meteoblue：${mb.configured === false ? "沒有設定金鑰" : mb.ok ? "可用" : mb.skipped ? "這一輪沒有檢查" : mb.error || "—"}`));
    if (d.air_quality) src.push(h("li", {}, `空氣品質（CAMS）：${d.air_quality.ok ? "可用" : d.air_quality.error}`));
    const sr = d.single_runs || {};
    if (sr.checked) src.push(h("li", {}, `歷史重播（Single Runs API）：${sr.ok ? "可用" : sr.error || "不可用"}`));
    const origins = Object.entries(m.predictions_by_origin || {}).map(([k, v]) =>
      `${ORIGIN[k] || k} ${v.issues} 次發布、${v.n} 筆預測（${(v.first || "").slice(0, 10)}～${(v.last || "").slice(0, 10)}）`);
    return [
      kv([
        ["資料產生時間", t16(m.generated_at)],
        ["最近一次預報", f && f.issue_time ? t16(f.issue_time) : "沒有已發布的預報"],
        ["近 7 天每小時執行", hl.hourly_success_7d == null ? "—" : `${Math.round(hl.hourly_success_7d * 100)}%（${hl.ok_hours_7d ?? 0}/${hl.expected_hours_7d ?? 0} 小時成功）`],
        ["Open-Meteo 加權呼叫（24 小時）", m.budget ? `${m.budget.weighted_calls_24h} / ${m.budget.limit_per_day}`
          + (m.budget.by_kind_24h ? `（${Object.entries(m.budget.by_kind_24h).map(([k, v]) => `${KIND_NAME[k] || k} ${v.weight}`).join("、")}）` : "") : "—"],
        ["攝影點", m.sites_total != null ? `${m.sites_total} 個座標，已有地形資料 ${m.sites_active} 個` : "—"],
        terrainLine(m.terrain),
        replayLine(m.replay),
        lagLine(m.model_lags),
        origins.length ? ["預測紀錄", origins.join("；")] : null
      ]),
      ...(backfillView(m.backfill) || []),
      h("h3", {}, "最近的執行"),
      runs.length ? table(["開始", "種類", "結果", "失敗步驟與耗時"], runs) : h("p", { class: "meta" }, "執行紀錄是空的。"),
      h("h3", {}, `資料來源檢查（${t16(d.checked_at)}）`), h("ul", {}, src),
      (m.notes || []).length ? h("details", {}, h("summary", {}, `這一輪的系統訊息（${m.notes.length}）`),
        h("ul", {}, m.notes.map((n) => h("li", { class: "meta" }, n)))) : null
    ];
  }

  /* ---------------- 實際觀測 ---------------- */
  function observationsView(m) {
    const o = m.observations || {};
    const st = o.status || {};
    const me = st.metar || {};
    const sta = st.station || {};
    const hist = o.history || {};
    const tot = st.totals || {};
    const countRows = [];
    for (const [src, byPh] of Object.entries((m.labels || {}).by_source || {})) {
      for (const [ph, v] of Object.entries(byPh)) {
        countRows.push(h("tr", {}, h("td", {}, SRC[src] || src), h("td", { class: "l" }, P[ph] || ph), h("td", {}, v.n),
          h("td", {}, v.positive ?? 0), h("td", {}, v.n ? pct((v.positive || 0) / v.n) : "—")));
      }
    }
    const metarRows = Object.entries(o.metar_stations || {}).map(([site, list]) => h("tr", {},
      h("td", {}, sn(site)),
      h("td", { class: "wrap" }, list.map((x) => `${x.icao}${x.name ? ` ${x.name}` : ""}（${[x.distance_km != null ? `${x.distance_km} km` : null,
        x.elev_m != null ? `標高 ${Math.round(x.elev_m)} m` : null].filter(Boolean).join("，")}）`).join("、"))));
    for (const [site, why] of Object.entries(o.no_metar || {})) {
      metarRows.push(h("tr", {}, h("td", {}, sn(site)), h("td", { class: "wrap meta" }, `不做機場條件比對：${why || "附近沒有可代表的機場"}`)));
    }
    const pairs = Object.entries(((m.background || {}).cwa_obs || {}).sites || {}).map(([site, roles]) => h("tr", {},
      h("td", {}, sn(site)),
      h("td", { class: "wrap" }, Object.entries(roles).map(([role, v]) =>
        `${ROLE[role] || role} ${v.name}（${v.id}，${v.elev_m ?? "?"} m，${v.distance_km} km）`).join("；"))));
    const totalText = (src) => Object.entries(tot[src] || {}).map(([ph, v]) => `${P[ph] || ph} ${v.n} 次（符合 ${v.occurred}）`).join("、") || "0 次";
    return [
      h("p", {}, "用公開的實際觀測判斷「預報的條件有沒有出現」，每小時自動抓取、寫入標註；排序在人工回報與已驗證的鏡頭判讀之後。"),
      h("h3", {}, "日出日落：附近機場的 METAR"),
      kv([
        ["累計標註", totalText("obs_metar")],
        ["這一輪", me.error ? h("span", { class: "err" }, me.error)
          : `檢查 ${me.windows ?? 0} 個已結束的太陽事件，取得 ${me.reports ?? 0} 筆報告（來源 ${me.source || "—"}），寫入 ${me.labeled ?? 0} 筆`],
        ["最近一次寫入", me.last_ok_local ? t16(me.last_ok_local) : "—"],
        ["條件符合的定義", "太陽事件前後 45 分鐘內最接近的一筆：高雲（觀測點上方 300 m 以上、離地 6500 呎以上）3/8–7/8，觀測點高度的雲不超過 4/8，沒有降水；低於山頂 200 m 的雲層不算遮擋。"]
      ]),
      metarRows.length ? table(["觀測點", "機場（距離、標高取自 IEM 存檔）"], metarRows) : null,
      h("h3", {}, "雲海與琉璃光：氣象署上下兩站"),
      kv([
        ["累計標註", totalText("obs_station")],
        ["這一輪", sta.error ? h("span", { class: "err" }, sta.error)
          : `檢查 ${sta.windows ?? 0} 個已結束的逐時時段，寫入 ${sta.labeled ?? 0} 筆${Object.keys(sta.by_pair || {}).length ? `（${Object.entries(sta.by_pair).map(([k, v]) => `${k} ${v}`).join("、")}）` : ""}`],
        ["30 天逐時歷史（C-B0024-001）", hist.ok
          ? `${t16(hist.fetched_at_local)} 取得 ${hist.rows} 筆，${t16(hist.first_local)}～${t16(hist.last_local)}；${Object.entries(hist.by_station || {}).map(([k, v]) => `${k} ${v} 筆`).join("、")}`
          : hist.error ? h("span", { class: "err" }, `${t16(hist.tried_at_local)} 失敗：${hist.error}`)
            : hist.note ? `${t16(hist.tried_at_local)}：${hist.note}` : "沒有設定 CWA_API_KEY 時不會抓"],
        ["條件符合的定義", "時段中間時刻前後 40 分鐘內：下方站濕度 ≥96%、能見度 <2 km 或起霧；上方站濕度 ≤85%、沒有霧雨。先用每小時保存的自動站，沒有時改用有人站的歷史。"]
      ]),
      pairs.length ? table(["觀測點", "選用的測站"], pairs) : null,
      h("h3", {}, "所有標註來源"),
      countRows.length ? table(["來源", "現象", "筆數", "發生／符合", "比例"], countRows) : h("p", { class: "meta" }, "標註表目前 0 筆。")
    ];
  }

  /* ---------------- 準確度 ---------------- */
  function binsTable(cb) {
    const rows = [];
    for (const [fam, bySrc] of Object.entries((cb || {}).families || {})) {
      for (const [src, s] of Object.entries(bySrc)) {
        const cell = (b) => (b && b.n ? `${pct(b.rate)}（${b.occurred}/${b.n}）` : "0 次");
        rows.push(h("tr", {}, h("td", {}, FAM[fam] || fam), h("td", { class: "l" }, SRC[src] || src), h("td", {}, s.n),
          h("td", {}, cell(s.bins[2])), h("td", {}, cell(s.bins[1])), h("td", {}, cell(s.bins[0])),
          h("td", {}, fmt(s.auc, 2)),
          h("td", { class: "l" }, Object.entries(s.origins || {}).map(([k, v]) => `${ORIGIN[k] || k} ${v}`).join("、"))));
      }
    }
    if (!rows.length) return h("p", { class: "meta" }, "指數分級比對：0 次（進度見上方「實際觀測」）。");
    return table(["景觀", "依據", "次數", "指數 ≥60", "30–60", "<30", "AUC", "預報來源"], rows);
  }
  function rollupTable(m) {
    const rows = [];
    for (const ph of ["FIRE_SS", "FIRE_SR", "SEA", "GLAZE"]) {
      const g = (m.rollup || {})[ph] || {};
      for (const [key, name] of [["live", "即時・機率"], ["index", "即時・指數"], ["index@hindcast", "回推・指數"]]) {
        const s = g[key] && g[key].all;
        if (!s) continue;
        const srcs = Object.entries(s.sources || {}).map(([k, v]) => `${SRC[k] || k} ${v}`).join("、");
        rows.push(h("tr", {}, h("td", {}, P[ph]), h("td", { class: "l" }, name), h("td", {}, s.n_windows), h("td", {}, s.n_pos),
          h("td", {}, fmt(s.brier)), h("td", {}, fmt(s.bss)), h("td", {}, fmt(s.auc)), h("td", {}, fmt(s.ece)), h("td", { class: "l" }, srcs || "—")));
      }
    }
    if (!rows.length) return h("p", { class: "meta" }, "滾動驗證：0 個已標註的時窗。");
    return table(["現象", "對象", "時窗", "發生", "Brier", "BSS", "AUC", "ECE", "標註來源"], rows);
  }
  function eventTable(m) {
    const rows = [];
    for (const ph of ["FIRE_SS", "FIRE_SR", "SEA", "GLAZE"]) {
      const g = (m.rollup || {})[ph] || {};
      for (const [key, name] of [["live", "即時・機率"], ["index", "即時・指數"], ["index@hindcast", "回推・指數"]]) {
        const s = g[key] && g[key].all;
        if (!s || !s.events) continue;
        const b = s.events.best || {};
        const v = s.events.value || {};
        rows.push(h("tr", {}, h("td", {}, P[ph]), h("td", { class: "l" }, name), h("td", {}, s.n_windows), h("td", {}, s.n_pos),
          h("td", {}, b.threshold == null ? "—" : key === "live" ? pct(b.threshold) : Math.round(b.threshold * 100)),
          h("td", {}, pct(b.pod)), h("td", {}, pct(b.far)), h("td", {}, fmt(b.csi, 2)), h("td", {}, fmt(b.pss, 2)),
          h("td", {}, fmt(v["0.1"] && v["0.1"].value, 2)), h("td", {}, fmt(v["0.3"] && v["0.3"].value, 2))));
      }
    }
    if (!rows.length) return null;
    return [h("h3", {}, "有沒有發生：事件式檢驗"), table(["現象", "對象", "時窗", "發生", "最佳門檻", "命中率", "誤報比例", "CSI", "PSS", "價值 α=0.1", "價值 α=0.3"], rows),
      h("p", { class: "meta" }, "命中率＝發生的時窗裡有報出的比例；誤報比例＝報出的時窗裡沒發生的比例。最佳門檻取 PSS 最高者（命中率減去「沒發生的時窗裡被報出的比例」）。價值是相對經濟價值：α 是出門成本與錯過損失之比，1＝完美，0＝不比氣候值好。")];
  }
  function baselineTable(m) {
    const rows = [];
    for (const [ph, res] of Object.entries(m.baselines || {})) {
      for (const [name, s] of Object.entries(res)) {
        const label = BASE[name] || (name.startsWith("member:") ? `單一模式 ${MODEL[name.slice(7)] || name.slice(7)}` : name);
        rows.push(h("tr", {}, h("td", {}, P[ph] || ph), h("td", { class: "l" }, label), h("td", {}, s.n),
          h("td", {}, fmt(s.auc, 3)), h("td", {}, fmt(s.brier, 3)), h("td", {}, fmt(s.best && s.best.pss, 2))));
      }
    }
    if (!rows.length) return null;
    return [h("h3", {}, "和簡單方法比（近 90 天）"), table(["現象", "方法", "樣本", "AUC", "Brier", "最佳 PSS"], rows),
      h("p", { class: "meta" }, "指數除以 100 算出的 Brier 只供參考；比較排序能力看 AUC 與 PSS。")];
  }
  function verifyView(m) {
    const o = m.observations || {};
    const po = m.positive_only || {};
    return [
      h("h3", {}, "指數高低與條件出現的關係"), binsTable(o.condition_bins),
      h("p", { class: "meta" }, "每個時窗只用事件開始前最後一次發布的預報。回推＝用當時已發布的模式預報重算，沒有用到事後資料。"),
      h("h3", {}, "近 30 天滾動驗證"), rollupTable(m),
      h("p", { class: "meta" }, "BSS 以同地點同月份的發生率為基準，大於 0 才勝過氣候值。"),
      eventTable(m), baselineTable(m),
      po.n ? h("p", {}, `只有「有發生」的回報 ${po.n} 筆：那一天的預測分數平均排在同地點前後 30 天的第 ${Math.round(po.mean_percentile * 100)} 百分位，${pct(po.share_above_median)} 高於中位數。`) : null
    ];
  }

  /* ---------------- 模型與校準 ---------------- */
  function modelsView(m) {
    const cal = (m.observations || {}).calibration || {};
    const rows = Object.entries(cal).map(([fam, c]) => h("tr", {},
      h("td", {}, FAM[fam] || fam),
      h("td", {}, `${c.windows} / ${c.need_windows}`),
      h("td", {}, `${c.occurred} / ${c.need_each}`), h("td", {}, `${c.not_occurred} / ${c.need_each}`),
      h("td", { class: "l" }, Object.entries(c.sources || {}).map(([k, v]) => `${SRC[k] || k} ${v}`).join("、") || "0"),
      h("td", { class: "l" }, (c.excluded || []).map((x) => SRC[x] || x).join("、") || "—")));
    const models = Object.entries(m.models || {}).map(([fam, v]) => {
      const c = v.champion || {};
      const ch = v.challenger;
      return h("tr", {}, h("td", {}, FAM[fam] || (fam.toLowerCase() === "physics" ? "物理模型" : fam)),
        h("td", { class: "l" }, c.version || "—"), h("td", { class: "l" }, c.kind || "—"), h("td", {}, t16(c.promoted_at)),
        h("td", { class: "l" }, ch ? `${ch.version}（${t16(ch.created_at)}）` : "—"));
    });
    const physKey = Object.keys(m.models || {}).find((k) => k.toLowerCase() === "physics");
    const phys = ((((m.models || {})[physKey]) || {}).champion || {}).params || {};
    const weights = Object.entries(phys.model_weights || {}).map(([k, v]) => `${MODEL[k] || k} ${fmt(v, 2)}`).join("、");
    const driftAll = Object.entries(m.drift || {});
    const drift = driftAll.filter(([, v]) => v.psi != null).map(([ph, v]) => `${P[ph] || ph} PSI ${fmt(v.psi, 2)}${v.alert ? "（偏移警示）" : ""}`).join("、")
      || (driftAll.length ? `最近 7 天 ${Math.max(...driftAll.map(([, v]) => v.n_cur || 0))} 筆即時預報、之前 30 天 ${Math.max(...driftAll.map(([, v]) => v.n_ref || 0))} 筆；兩段都有資料後才比較指數分布` : "");
    return [
      h("h3", {}, "機率校準的樣本進度"),
      rows.length ? table(["景觀", "可用時窗／門檻", "發生／門檻", "沒發生／門檻", "依來源", "不拿來校準的來源"], rows) : null,
      h("p", { class: "meta" }, "達到門檻後每週日訓練一次候選模型，樣本外 Brier 分數要確實變好才會換上；換上之後該景觀改顯示機率。機場觀測只看得到雲況，所以不拿來校準火燒雲的機率，但會列入上面的比對。"),
      h("h3", {}, "目前使用的模型"),
      table(["景觀", "版本", "種類", "啟用時間", "候選"], models),
      kv([
        weights ? ["模式權重", weights] : null,
        phys.peak_offset_deg != null ? ["最亮時刻修正", `${fmt(phys.peak_offset_deg, 2)}°（${phys.peak_events ?? 0} 次事件）`] : null,
        drift ? ["分數分布偏移", drift] : null
      ])
    ];
  }

  /* ---------------- 背景資料 ---------------- */
  function backgroundView(m) {
    const bg = m.background || {};
    const memberEntries = Object.entries(bg.members || {});
    const members = memberEntries.filter(([, s]) => s.n > 0).map(([k, s]) => h("tr", {},
      h("td", {}, MODEL[k] || k), h("td", { class: "l" }, s.active ? "已納入預報" : "背景試跑"), h("td", {}, s.n),
      h("td", {}, s.brier_without ?? ""), h("td", {}, s.brier_with ?? ""),
      h("td", {}, s.diff_ci && s.diff_ci.length ? `${s.diff_ci[0]} ~ ${s.diff_ci[1]}` : "")));
    const waiting = memberEntries.filter(([, s]) => !(s.n > 0)).map(([k, s]) =>
      `${MODEL[k] || k}：${s.since ? `從 ${s.since.slice(0, 16).replace("T", " ")} 開始記錄` : "還沒有記錄"}，有實際觀測標註的時窗都在那之前`);
    const AUXN = { obs_rh_down: "山下測站濕度", obs_rh_up: "山頂測站濕度" };
    const wrf = bg.cwa_wrf || {};
    const auxRows = [];
    for (const [fam, a] of Object.entries((m.observations || {}).aux_eval || {})) {
      for (const [name, s] of Object.entries(a.features || {})) {
        if (!s.n) continue;
        auxRows.push(h("tr", {}, h("td", {}, FAM[fam] || fam), h("td", { class: "l" }, AUXN[name] || name), h("td", {}, s.n),
          h("td", {}, `${pct(s.rate_high)}（${s.n_high}）`), h("td", {}, `${pct(s.rate_low)}（${s.n_low}）`), h("td", {}, s.split)));
      }
    }
    const chal = Object.entries(bg.aux || {}).filter(([, a]) => a).map(([fam, a]) => h("li", {}, `${FAM[fam] || fam}：`,
      a.chosen ? `已採用（${a.n_windows} 窗，Brier 差 95% 區間 ${(a.diff_ci || []).map((x) => fmt(x, 4)).join(" ~ ")}）`
        : `${a.windows_with_data ?? 0} 個有背景資料的時窗；${a.reason || "未採用"}`));
    return [
      h("h3", {}, "背景成員：加進集成會不會更準"),
      members.length ? table(["成員", "狀態", "比對時窗", "Brier（不含）", "Brier（含）", "差異 95% 區間"], members) : null,
      waiting.length ? h("ul", { class: "small" }, waiting.map((t) => h("li", {}, t))) : null,
      h("p", { class: "meta" }, "同一批已標註的時窗，比較集成含與不含這個成員的 Brier 分數。至少 30 個時窗、差異的 95% 區間整段小於 0，才會納入公開預報（每晚判定一次）。"),
      h("p", {}, wrf.init_local
        ? `氣象署 WRF 3 km：初始時間 ${t16(wrf.init_local)}，雲量${wrf.cloud_source === "model" ? "取自模式" : "由濕度推估"}，預報時間 ${(wrf.hours || []).join("、")} 小時`
          + (wrf.download_s != null ? `；下載 ${wrf.files} 個檔 ${(wrf.bytes / 1e6).toFixed(0)} MB 花 ${wrf.download_s} 秒，解碼 ${wrf.extract_s} 秒（${wrf.grid_type || "?"} 格點 ${wrf.grid_points ? wrf.grid_points.toLocaleString() : "?"} 點）` : "")
        : `氣象署 WRF 3 km：${bg.cwa_wrf_error ? `沒有取得（${bg.cwa_wrf_error.error}）` : "這一輪沒有取得"}`),
      bg.cwa_key ? null : h("p", { class: "meta" }, "沒有設定 CWA_API_KEY：測站觀測與 30 天歷史都不會抓。"),
      h("h3", {}, "背景特徵和條件的關係（模型採用前的直接比對）"),
      auxRows.length ? table(["景觀", "特徵", "時窗", "較高一半時符合率", "較低一半時符合率", "分界值"], auxRows)
        : h("p", { class: "meta" }, (m.observations || {}).aux_since
          ? `鄉鎮預報與測站濕度從 ${m.observations.aux_since.slice(0, 16).replace("T", " ")} 開始隨預報記錄；有實際觀測標註的時窗都在那之前，之後每個結束的日出日落、雲海時段都會加進來。`
          : "鄉鎮預報與測站濕度要設定 CWA_API_KEY 才會隨預報記錄。"),
      chal.length ? [h("h3", {}, "校準加入背景特徵"), h("ul", {}, chal)] : null
    ];
  }

  /* ---------------- 鏡頭 ---------------- */
  function approvedView(im, repo, by, allowed) {
    const cams = (im.cameras || []).filter((c) => c.active);
    const rows = cams.map((c) => h("tr", {},
      h("td", {}, c.id), h("td", { class: "l" }, sn(c.site_id)), h("td", { class: "l" }, (c.use || []).map((u) => P[u] || u).join("、")),
      h("td", {}, `${c.ok_24h}/${c.ok_24h + c.errors_24h}`), h("td", {}, t16(c.last_ok)),
      h("td", { class: "l" }, repo.url ? h("a", { href: issueUrl(repo, "[skyglow] remove", `${c.id}\n`), target: "_blank", rel: "noopener" }, "移除") : "")));
    const judges = [];
    for (const [fam, byCam] of Object.entries(im.judges || {})) {
      for (const [cam, s] of Object.entries(byCam)) {
        judges.push(h("li", {}, `${FAM[fam] || fam}　${cam}：${JSTAT[s.status] || s.status}（已確認 ${s.n} 窗、其中發生 ${s.n_pos}`,
          s.cv_acc == null ? "" : `；交叉驗證準確率 ${Math.round(s.cv_acc * 100)}%`, "）"));
      }
    }
    const agree = Object.entries(by || {}).map(([src, v]) => h("li", {}, `${SRC[src] || src}：`,
      `和人工回報比對 ${v.n} 窗${v.rate == null ? "" : `，一致 ${Math.round(v.rate * 100)}%`}`,
      v.obs && v.obs.n ? `；和${SRC[v.obs.source] || v.obs.source}比對 ${v.obs.n} 窗，一致 ${pct(v.obs.rate)}` : "",
      allowed.has(src) ? "（已列入驗證）" : "（人工比對達 20 窗且一致 85% 以上才列入驗證）"));
    const errs = cams.filter((c) => c.last_error).map((c) => h("li", { class: "meta" }, `${c.id}：${c.last_error}`));
    return [
      h("h3", {}, `已啟用（${cams.length} 支）`),
      cams.length ? table(["鏡頭", "觀測點", "用途", "24 小時成功/嘗試", "最後成功", ""], rows) : h("p", { class: "meta" }, "已啟用 0 支：從下面的候選清單勾選核准。"),
      judges.length ? h("ul", {}, judges) : null,
      agree.length ? h("ul", {}, agree) : null,
      errs.length ? h("details", {}, h("summary", {}, "最近的錯誤"), h("ul", {}, errs)) : null
    ];
  }

  /* 人工打開畫面檢查過的候選（config/camera_shortlist.yaml） */
  function shortlistView(sl, sites, repo) {
    const list = (sl && sl.cameras) || [];
    if (sl && sl.error) return h("p", { class: "err" }, `camera_shortlist.yaml 讀取失敗：${sl.error}`);
    if (!list.length) return null;
    const phenOf = Object.fromEntries((sites || []).map((s) => [s.site_id, s.phenomena]));
    const order = (sites || []).map((s) => s.site_id);
    const groups = {};
    for (const c of list) (groups[c.site_id] = groups[c.site_id] || []).push(c);
    const items = [];
    const blocks = Object.keys(groups).sort((a, b) => order.indexOf(a) - order.indexOf(b)).map((site) => {
      const cs = groups[site];
      return h("div", { class: "short-site" }, h("h4", {}, sn(site)), cs.map((c) => {
        const live = c.kind === "thb";
        const uses = live ? (phenOf[c.site_id] || []).map((u) => h("label", { class: "pill" },
          h("input", { type: "checkbox", value: u, checked: (c.use || []).includes(u), disabled: !repo.url }), P[u] || u)) : [];
        if (live) items.push({ c, uses });
        const where = [c.distance_km != null ? `${c.distance_km} km` : null, c.bearing_deg != null ? `方位 ${c.bearing_deg}°` : null,
          c.sky != null ? `天空約 ${Math.round(c.sky * 100)}%` : null].filter(Boolean).join("，");
        const link = live
          ? (c.snapshot_url ? h("a", { href: c.snapshot_url, target: "_blank", rel: "noopener" }, "看即時畫面（公路局快照）")
            : c.in_list === false ? h("span", { class: "err" }, "公路局最新清單裡已找不到這支鏡頭") : null)
          : h("a", { href: c.url, target: "_blank", rel: "noopener" }, "看官方直播");
        return h("div", { class: `short-cam v-${String(c.verdict || "").slice(0, 2)}` },
          h("p", { class: "short-head" }, h("span", { class: "verdict" }, c.verdict || ""), h("strong", {}, c.name || c.id),
            c.approved ? h("span", { class: "tag" }, "已啟用") : null),
          h("p", { class: "meta" }, [live ? `公路局 ${c.id}` : "YouTube 直播（只能人工看，不自動擷取）", where].filter(Boolean).join("　")),
          h("p", { class: "small" }, [c.facing, c.view].filter(Boolean).join("；")),
          h("p", { class: "small" }, link),
          uses.length ? h("div", { class: "radios" }, uses) : null);
      }));
    });
    const out = h("p", { class: "meta" }, repo.url ? "" : NO_REPO("approve", "每行寫「鏡頭編號 觀測點 用途」，用途如 FIRE_SS,SEA"));
    const approve = () => {
      const lines = items.map((r) => {
        const picked = r.uses.map((l) => l.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
        return picked.length ? `${r.c.id} ${r.c.site_id} ${picked.join(",")}` : null;
      }).filter(Boolean);
      if (!lines.length) { out.textContent = "還沒有勾選任何用途。"; return; }
      window.open(issueUrl(repo, "[skyglow] approve", lines.join("\n") + "\n"), "_blank", "noopener");
      out.textContent = `已開啟 GitHub（${lines.length} 支鏡頭），按下 Submit 後幾分鐘內生效。`;
    };
    return [h("p", { class: "meta" }, `${sl.checked_at || ""} 逐一打開畫面檢查的結果：公路局鏡頭勾選用途後核准（預先勾的是建議）；YouTube 直播依服務條款只能人工看，看到的結果可以在下方「抽查」回報。距離、方位是從觀測點量到鏡頭位置。`),
      blocks, items.length ? h("p", {}, h("button", { type: "button", onclick: approve, disabled: !repo.url }, "核准勾選的鏡頭（開 GitHub issue）")) : null, out];
  }

  function candidatesView(cands, sites, repo) {
    const list = (cands && cands.candidates) || [];
    const phenOf = Object.fromEntries((sites || []).map((s) => [s.site_id, s.phenomena]));
    const siteSel = h("select", { "aria-label": "觀測點" }, (sites || []).filter((s) => s.enabled).map((s) => h("option", { value: s.site_id }, s.name)));
    const radius = h("input", { type: "number", min: 1, max: 40, value: 15, style: "width:4.5em", "aria-label": "半徑（公里）" });
    const discover = () => window.open(issueUrl(repo, "[skyglow] discover", `site: ${siteSel.value}\nradius_km: ${radius.value}\n`), "_blank", "noopener");
    const head = h("p", {}, "每天 12:07 自動搜尋一次。也可以現在找：", siteSel, " 方圓 ", radius, " 公里 ",
      h("button", { type: "button", onclick: discover, disabled: !repo.url }, "開始找（開 GitHub issue）"),
      repo.url ? null : h("span", { class: "meta nl" }, NO_REPO("discover", "內容寫「site: 觀測點代號」與「radius_km: 公里數」")));
    if (!list.length) {
      return [head, h("p", { class: "meta" }, cands ? `最近一次搜尋（${new Date((cands.generated_at || 0) * 1000).toLocaleString("zh-TW")}）找到 0 支。`
        : "候選清單 0 份：每天 12:07 自動搜尋；新版第一次在白天（9–16 時）執行每小時預報時，也會先搜尋一次。")];
    }
    const groups = {};
    for (const c of list) (groups[c.site_id] = groups[c.site_id] || []).push(c);
    const items = [];
    const blocks = Object.entries(groups).map(([site, cs]) => {
      cs.sort((a, b) => (b.error ? -1 : 0) - (a.error ? -1 : 0) || (b.sky_score ?? -1) - (a.sky_score ?? -1) || a.distance_km - b.distance_km);
      const ok = cs.filter((c) => !c.error).length;
      const sky = cs.filter((c) => (c.sky_score ?? 0) >= 0.25).length;
      return [h("h3", { class: "cand-site" }, sn(site)),
        h("p", { class: "meta" }, `${cs.length} 支候選，${ok} 支抓得到畫面，${sky} 支看得到天空`),
        cs.map((c) => {
          const uses = (phenOf[c.site_id] || []).map((u) => h("label", { class: "pill" },
            h("input", { type: "checkbox", value: u, checked: (c.suggested_use || "").split(",").includes(u) }), P[u] || u));
          const thumb = viewKey && c.thumb ? h("div", { class: "thumbs" }) : null;
          if (thumb) imgFrom(Promise.resolve(b64(c.thumb))).then((img) => thumb.append(img));
          items.push({ c, uses });
          return h("div", { class: "cand" },
            h("h4", {}, c.cctv_id),
            h("ul", { class: "facts small" },
              h("li", {}, h("span", {}, "位置"), `${c.road || ""} ${c.mile || ""}`.trim() || "—"),
              h("li", {}, h("span", {}, "距離"), `${c.distance_km} km${c.side ? `，在觀測點${c.side}方` : ""}`),
              h("li", {}, h("span", {}, "畫面"), c.error ? h("span", { class: "err" }, c.error) : `${c.width && c.height ? `${c.width}×${c.height}` : "已取得"}${c.bytes ? `，${Math.round(c.bytes / 1024)} KB` : ""}`),
              c.sky_score != null ? h("li", {}, h("span", {}, "天空分數"), fmt(c.sky_score, 2)) : null,
              h("li", {}, h("span", {}, "檢查時太陽高度"), `${c.sun_alt_deg}°`)),
            c.hint ? h("p", { class: "meta" }, c.hint) : null,
            thumb, h("div", { class: "radios" }, uses));
        })];
    });
    const out = h("p", { class: "meta" }, repo.url ? "" : NO_REPO("approve", "每行寫「鏡頭編號 觀測點 用途」，用途如 FIRE_SS,SEA"));
    const approve = () => {
      const lines = items.map((r) => {
        const picked = r.uses.map((l) => l.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
        return picked.length ? `${r.c.cctv_id} ${r.c.site_id} ${picked.join(",")}` : null;
      }).filter(Boolean);
      if (!lines.length) { out.textContent = "還沒有勾選任何用途。"; return; }
      window.open(issueUrl(repo, "[skyglow] approve", lines.join("\n") + "\n"), "_blank", "noopener");
      out.textContent = `已開啟 GitHub（${lines.length} 支鏡頭），按下 Submit 後幾分鐘內生效。`;
    };
    return [head, h("p", { class: "meta" }, `候選清單：${new Date((cands.generated_at || 0) * 1000).toLocaleString("zh-TW")} 搜尋。勾選用途代表核准；預先勾選的是程式依畫面猜的，請看縮圖確認方向。`),
      blocks, h("p", {}, h("button", { type: "button", onclick: approve, disabled: !repo.url }, "核准勾選的鏡頭（開 GitHub issue）")), out];
  }

  /* ---------------- 抽查 ---------------- */
  // A spot-check item leaves the list as soon as a GitHub issue that carries it is found (opened by the repo owner,
  // titled "[skyglow] review"); the intake workflow also records it in labels/reviewed.csv, so the next build leaves it
  // out for good. "看不出來" is sent too (an empty grade: seen, not a label), so sending ends the round.
  const reviewState = { review: { items: [] }, repo: {}, im: {}, sent: { keys: new Map(), ok: false }, confirm: "", waiting: null };
  async function reviewIssues(repo) {
    if (!repo || !repo.repo) return { keys: new Map(), ok: false };
    const owner = repo.repo.split("/")[0];
    try {
      const r = await fetch(`https://api.github.com/repos/${repo.repo}/issues?state=all&creator=${encodeURIComponent(owner)}&per_page=50&sort=created&direction=desc`,
        { headers: { Accept: "application/vnd.github+json" }, cache: "no-store" });
      if (!r.ok) return { keys: new Map(), ok: false, error: `HTTP ${r.status}` };
      const keys = new Map();
      for (const i of await r.json()) {
        if (i.pull_request || !/^\s*\[skyglow\]\s*review\b/i.test(i.title || "") || (i.user && i.user.login !== owner)) continue;
        for (const line of (i.body || "").split(/\r?\n/)) {
          const c = line.split(",").map((x) => x.trim());
          if (c.length !== 9 || c[0] === "site_id") continue;
          const ph = c[1].toUpperCase();
          const key = ph.startsWith("FIRE_") ? `${c[0]}|${ph}|${c[2]}` : (/^\d{1,2}$/.test(c[3]) ? `${c[0]}|${ph}|${c[2]}T${c[3].padStart(2, "0")}` : null);
          if (key && !keys.has(key)) keys.set(key, { number: i.number, url: i.html_url });
        }
      }
      return { keys, ok: true };
    } catch (e) {
      return { keys: new Map(), ok: false, error: e.message };
    }
  }
  function waitForIssue(keys) {
    const st = reviewState;              // one object for the page's lifetime: re-renders update it in place
    if (st.waiting) clearTimeout(st.waiting.timer);
    const w = { keys, tries: 0, timer: null };
    st.waiting = w;
    const check = async () => {
      if (st.waiting !== w) return;
      w.tries += 1;
      const sent = await reviewIssues(st.repo);
      if (sent.ok && keys.every((k) => sent.keys.has(k))) {
        const nums = [...new Set(keys.map((k) => `#${sent.keys.get(k).number}`))];
        st.waiting = null;
        st.sent = sent;
        st.confirm = `已確認 GitHub Issue ${nums.join("、")} 收到 ${keys.length} 筆，這一輪抽查結束；寫回 repo 後網頁會自動更新。`;
        renderReview();
        return;
      }
      if (w.tries < 15) w.timer = setTimeout(check, 20000);
      else {
        st.waiting = null;
        const out = document.getElementById("review-out");
        if (out) out.textContent = "5 分鐘內沒有在 GitHub 看到這張 Issue。如果還沒按 Submit new issue，按下後重新整理這一頁即可。";
      }
    };
    w.check = check;
    w.timer = setTimeout(check, 10000);
  }
  document.addEventListener("visibilitychange", () => {
    const w = reviewState.waiting;
    if (document.visibilityState === "visible" && w && w.check) { clearTimeout(w.timer); w.check(); }
  });

  function reviewView() {
    const { review, repo, sent, confirm } = reviewState;
    const all = review.items || [];
    const gone = all.filter((it) => sent.keys.has(it.window_id));
    const items = all.filter((it) => !sent.keys.has(it.window_id));
    const goneNote = gone.length ? h("p", { class: "meta" }, `已送進 GitHub Issue 的 ${gone.length} 個項目不再列出（`
      + `${[...new Set(gone.map((it) => `#${sent.keys.get(it.window_id).number}`))].join("、")}）。`) : null;
    const confirmNote = confirm ? h("p", { class: "ok-note" }, confirm) : null;
    if (!items.length) {
      return h("div", {}, confirmNote, goneNote, h("p", { class: "meta" }, all.length
        ? "這一輪的抽查已經結束。新的抽查項目會在下一批鏡頭判讀後出現。"
        : "近 7 天需要抽查的時段：0 個（有鏡頭判讀後，判讀器最沒把握的時段會出現在這裡）。"));
    }
    const forms = items.map((it) => {
      const name = `g-${it.window_id}`;
      const radios = GRADES.map(([v, label], i) => h("label", { class: "pill" },
        h("input", { type: "radio", name, value: v, checked: i === 0 }), label));
      const time = h("input", { type: "text", size: 5, placeholder: it.hint_time, "aria-label": "最明顯時刻" });
      const card = h("div", { class: "review-item" },
        h("h4", {}, `${it.site}　${P[it.phenomenon] || it.phenomenon}　`,
          h("span", { class: "meta" }, `${it.date}${it.hour === "" ? "" : ` ${String(it.hour).padStart(2, "0")} 時`}`)),
        h("p", { class: "meta" }, `判讀器猜「${it.judge_occurred ? "有" : "沒有"}」（機率 ${Math.round((it.judge_p || 0) * 100)}%，${String(it.judge || "").startsWith("learned") ? "學習型" : "規則"}）`),
        thumbRow(it.thumbs),
        h("div", { class: "radios" }, radios),
        h("label", { class: "meta" }, "最明顯時刻（可留空） ", time));
      return { it, name, time, card };
    });
    const out = h("p", { class: "meta", id: "review-out" }, repo.url ? "" : NO_REPO("review", "內容是 labels/reports.csv 格式的列"));
    const send = () => {
      const rows = [];
      let answered = 0;
      for (const f of forms) {
        const v = (document.querySelector(`input[name="${CSS.escape(f.name)}"]:checked`) || {}).value || "";
        const t = f.time.value.trim();
        if (t && !/^\d{1,2}:\d{2}$/.test(t)) { out.textContent = `時間格式要像 ${f.it.hint_time}`; return; }
        if (v) answered += 1;
        rows.push([f.it.site_id, f.it.phenomenon, f.it.date, f.it.hour, v, v ? t : "", 0, "web", v ? "spot check" : "spot check: unsure"].join(","));
      }
      const body = `<!-- 送出後由 GitHub Actions 寫進 labels/reports.csv（看不出來的只記為看過），完成後自動關閉 -->\n\`\`\`csv\n${HEADER}\n${rows.join("\n")}\n\`\`\`\n`;
      window.open(issueUrl(repo, `[skyglow] review ${new Date().toISOString().slice(0, 10)}`, body), "_blank", "noopener");
      out.textContent = `已開啟 GitHub（${rows.length} 筆：有答案 ${answered}、看不出來 ${rows.length - answered}）。`
        + "在 GitHub 按下 Submit new issue 後，這裡一確認收到就把這些項目移除，結束這一輪。";
      waitForIssue(forms.map((f) => f.it.window_id));
    };
    return h("div", {}, confirmNote, goneNote, forms.map((f) => f.card),
      h("p", { class: "meta" }, `這一輪 ${forms.length} 個項目會一起送出；選「看不出來」的只記為看過、不當標註，送出後不再列出。`),
      h("p", {}, h("button", { type: "button", onclick: send, disabled: !repo.url }, "送出這一輪的抽查（開 GitHub issue）")), out);
  }
  function renderReview() {
    const im = reviewState.im || {};
    fill("review", [keyBox(im, render), reviewView(), h("h3", {}, "最近的判讀與回報"), recentView(im)]);
  }

  function recentView(im) {
    const rows = (im.recent || []).slice(0, 30);
    if (!rows.length) return h("p", { class: "meta" }, "近 7 天鏡頭判讀與人工回報：0 筆。");
    const src = { report: "人工", webcam: "鏡頭", webcam_sea: "鏡頭", webcam_glaze: "鏡頭" };
    return table(["時段", "觀測點", "現象", "結果", "來源"], rows.map((r) => h("tr", {}, h("td", {}, r.target_key), h("td", { class: "l" }, r.site),
      h("td", { class: "l" }, P[r.phenomenon] || r.phenomenon), h("td", { class: "l" }, r.occurred ? `有（${r.grade ?? "?"} 級）` : "沒有"),
      h("td", { class: "l" }, `${src[r.source] || r.source}${r.annotator ? `・${r.annotator}` : ""}`))));
  }

  /* ---------------- page ---------------- */
  function fill(id, nodes) {
    const box = document.querySelector(`#${id} .body`);
    if (box) box.replaceChildren(...[nodes].flat(Infinity).filter(Boolean));
  }

  async function render() {
    let m, f, review, cands, sites, reports;
    try {
      [m, f, review, sites] = await Promise.all([json("data/metrics.json"), json("data/overview.json").catch(() => null),
        json("data/review.json").catch(() => ({ items: [] })), json("data/sites.json").catch(() => [])]);
      cands = await json("data/candidates.json").catch(() => null);
      reports = await json("data/reports.json").catch(() => null);
    } catch (e) {
      document.getElementById("when").textContent = `資料讀取失敗（${e.message}）`;
      return;
    }
    siteName = Object.fromEntries((sites || []).map((s) => [s.site_id, s.name]));
    document.getElementById("when").textContent = `資料時間 ${t16(m.generated_at)}`;
    const im = m.imagery || {};
    const repo = m.repo || {};
    if (!viewKey && im.thumbs_enabled) {
      const saved = store(true);
      if (saved) {
        try { viewKey = await unlock(im, saved); } catch (e) { store(false, null); }
      }
    }
    const lab = m.labels || {};
    fill("status", statusView(m, f));
    fill("reports", reportsView(reports));
    fill("observations", observationsView(m));
    fill("verify", verifyView(m));
    fill("models", modelsView(m));
    fill("background", backgroundView(m));
    fill("cameras", [keyBox(im, render), approvedView(im, repo, (lab.agreement || {}).by_source, new Set(lab.allowed_sources || [])),
      (im.shortlist && (im.shortlist.cameras || []).length) ? h("h3", {}, "人工檢查過的候選") : null, shortlistView(im.shortlist, sites, repo),
      h("h3", {}, "每日自動搜尋的候選"), candidatesView(cands, sites, repo),
      im.list_refresh ? h("p", { class: "meta" }, im.list_refresh.ok ? `公路局鏡頭清單 ${im.list_refresh.cameras_in_list} 支${(im.list_refresh.missing || []).length ? `；清單中已找不到：${im.list_refresh.missing.join("、")}` : ""}` : `公路局鏡頭清單更新失敗：${im.list_refresh.error}`) : null,
      h("p", { class: "meta" }, "影像來源：交通部公路局即時影像（政府資料開放授權條款第 1 版）。影像只在執行環境判讀，不公開。")]);
    Object.assign(reviewState, { review: review || { items: [] }, repo, im });
    renderReview();
    if (!reviewState.waiting) {
      reviewState.sent = await reviewIssues(repo);   // items already sent in an issue leave the list right away
      renderReview();
    }
  }

  render();
})();
