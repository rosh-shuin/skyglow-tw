"use strict";
/* 影像判讀、抽查、鏡頭核准與背景資料。
   網頁本身不能寫入 repository：按鈕會開一個預先填好的 GitHub issue，由 intake 工作流程（只接受 repo 擁有者）
   寫回 labels/reports.csv 或 config/cameras_approved.json。縮圖是加密檔，只在這個瀏覽器用你輸入的密碼解開。 */

(() => {
  const P = { FIRE_SS: "日落火燒雲", FIRE_SR: "朝燒", SEA: "雲海", GLAZE: "琉璃光" };
  const GRADES = [["", "看不出來"], ["0", "沒發生"], ["1", "弱"], ["2", "明顯"], ["3", "強"]];
  const HEADER = "site_id,phenomenon,date,hour,grade,peak_time,positive_only,annotator,note";
  const KEY_STORE = "skyglow_view_key";
  const MEMBER = { meteoblue: "meteoblue", cwa_wrf3: "氣象署 WRF 3 km" };
  const SLOT = { first: "開始", peak: "最亮", last: "最後" };
  let viewKey = null;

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

  async function json(path) {
    const r = await fetch(`${path}?t=${Date.now()}`, { cache: "no-store" });
    if (!r.ok) throw new Error(`${path} ${r.status}`);
    return r.json();
  }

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
      return h("span", { class: "meta" }, "（無法解開）");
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
      return h("p", { class: "meta" }, "沒有設定檢視密碼（SKYGLOW_VIEW_KEY），系統不保留任何影像；只能依判讀數字與你自己的觀察抽查。");
    }
    if (viewKey) {
      return h("p", { class: "meta" }, "縮圖已用你的密碼在這台裝置解開。",
        h("button", { type: "button", class: "link", onclick: () => { viewKey = null; store(false, null); rerender(); } }, "忘記密碼"));
    }
    const input = h("input", { type: "password", autocomplete: "current-password", placeholder: "檢視密碼" });
    const keep = h("input", { type: "checkbox" });
    const msg = h("span", { class: "meta" });
    const go = async () => {
      msg.textContent = "驗證中…";
      const pass = input.value.trim();  // the workflows strip SKYGLOW_VIEW_KEY the same way
      try {
        viewKey = await unlock(im, pass);
        store(false, { pass, remember: keep.checked });
        rerender();
      } catch (e) {
        msg.textContent = "密碼不對。";
      }
    };
    return h("div", { class: "keybox" }, input, h("label", {}, keep, "記住在這台裝置"),
      h("button", { type: "button", onclick: go }, "顯示縮圖"), msg);
  }

  function reviewView(review, repo) {
    const items = review.items || [];
    if (!items.length) return h("p", { class: "meta" }, "近 7 天沒有需要抽查的時段。");
    const forms = items.map((it) => {
      const name = `g-${it.window_id}`;
      const radios = GRADES.map(([v, label], i) => h("label", { class: "pill" },
        h("input", { type: "radio", name, value: v, checked: i === 0 }), label));
      const time = h("input", { type: "text", size: 5, placeholder: it.hint_time, "aria-label": "最明顯時刻" });
      const judge = it.judge_occurred ? "有" : "沒有";
      const card = h("div", { class: "review-item" },
        h("h4", {}, `${it.site}・${P[it.phenomenon] || it.phenomenon}`,
          h("span", { class: "meta" }, `${it.date}${it.hour === "" ? "" : ` ${String(it.hour).padStart(2, "0")} 時`}`)),
        h("p", { class: "meta" }, `判讀器猜「${judge}」（機率 ${Math.round((it.judge_p || 0) * 100)}%，${it.judge.startsWith("learned") ? "學習型" : "規則"}）`),
        thumbRow(it.thumbs),
        h("div", { class: "radios" }, radios),
        h("label", { class: "meta" }, "最明顯時刻（可留空）", time));
      return { it, name, time, card };
    });
    const out = h("p", { class: "meta" });
    const send = () => {
      const rows = [];
      for (const f of forms) {
        const v = (document.querySelector(`input[name="${CSS.escape(f.name)}"]:checked`) || {}).value;
        if (!v) continue;
        const t = f.time.value.trim();
        if (t && !/^\d{1,2}:\d{2}$/.test(t)) { out.textContent = `時間格式要像 ${f.it.hint_time}`; return; }
        rows.push([f.it.site_id, f.it.phenomenon, f.it.date, f.it.hour, v, t, 0, "web", "spot check"].join(","));
      }
      if (!rows.length) { out.textContent = "還沒有選任何答案。"; return; }
      const body = `<!-- 送出後由 GitHub Actions 寫進 labels/reports.csv，完成後自動關閉 -->\n\`\`\`csv\n${HEADER}\n${rows.join("\n")}\n\`\`\`\n`;
      window.open(issueUrl(repo, `[skyglow] review ${new Date().toISOString().slice(0, 10)}`, body), "_blank", "noopener");
      out.textContent = `已開啟 GitHub（${rows.length} 筆）。按下 Submit 後幾分鐘內寫入。`;
    };
    return h("div", {}, forms.map((f) => f.card),
      h("p", {}, h("button", { type: "button", onclick: send, disabled: !repo.url }, "送出抽查結果（開 GitHub issue）")), out);
  }

  function candidatesView(cands, sites, repo) {
    const list = (cands && cands.candidates) || [];
    const phenOf = Object.fromEntries((sites || []).map((s) => [s.site_id, s.phenomena]));
    const siteSel = h("select", {}, (sites || []).filter((s) => s.enabled).map((s) => h("option", { value: s.site_id }, s.name)));
    const radius = h("input", { type: "number", min: 1, max: 30, value: 8, style: "width:4em" });
    const discover = () => window.open(issueUrl(repo, "[skyglow] discover", `site: ${siteSel.value}\nradius_km: ${radius.value}\n`), "_blank", "noopener");
    const head = h("p", {}, "在 ", siteSel, " 方圓 ", radius, " 公里找公路局鏡頭 ",
      h("button", { type: "button", onclick: discover, disabled: !repo.url }, "開始找（開 GitHub issue）"));
    if (!list.length) return h("div", {}, head, h("p", { class: "meta" }, "還沒有候選鏡頭。"));
    const rows = list.map((c) => {
      const uses = (phenOf[c.site_id] || []).map((u) => h("label", { class: "pill" },
        h("input", { type: "checkbox", value: u, checked: (c.suggested_use || "").split(",").includes(u) }), P[u] || u));
      const thumb = viewKey && c.thumb ? h("div", { class: "thumbs" }) : null;
      if (thumb) imgFrom(Promise.resolve(b64(c.thumb))).then((img) => thumb.append(img));
      return { c, uses, node: h("div", { class: "review-item" },
        h("h4", {}, `${c.cctv_id}`, h("span", { class: "meta" }, `${c.road || ""} ${c.mile || ""}・距 ${c.distance_km} km`)),
        thumb,
        h("p", { class: "meta" }, `天空分數 ${c.sky_score ?? "—"}・${c.hint || c.error || ""}`),
        h("div", { class: "radios" }, uses)) };
    });
    const out = h("p", { class: "meta" });
    const approve = () => {
      const lines = rows.map((r) => {
        const picked = r.uses.map((l) => l.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
        return picked.length ? `${r.c.cctv_id} ${r.c.site_id} ${picked.join(",")}` : null;
      }).filter(Boolean);
      if (!lines.length) { out.textContent = "沒有勾選任何用途。"; return; }
      window.open(issueUrl(repo, "[skyglow] approve", lines.join("\n") + "\n"), "_blank", "noopener");
      out.textContent = `已開啟 GitHub（${lines.length} 支鏡頭）。`;
    };
    return h("div", {}, head, h("p", { class: "meta" }, `候選清單時間：${new Date((cands.generated_at || 0) * 1000).toLocaleString("zh-TW")}`),
      rows.map((r) => r.node), h("p", {}, h("button", { type: "button", onclick: approve, disabled: !repo.url }, "核准勾選的鏡頭（開 GitHub issue）")), out);
  }

  function approvedView(im, repo) {
    const cams = (im.cameras || []).filter((c) => c.active);
    if (!cams.length) return null;
    return h("details", {}, h("summary", {}, `已啟用的鏡頭（${cams.length}）`),
      h("ul", {}, cams.map((c) => h("li", {}, `${c.id}（${c.site_id}；${(c.use || []).map((u) => P[u] || u).join("、")}） `,
        h("a", { href: issueUrl(repo, "[skyglow] remove", `${c.id}\n`), target: "_blank", rel: "noopener" }, "移除")))));
  }

  function recentView(im) {
    const rows = (im.recent || []).slice(0, 30);
    if (!rows.length) return h("p", { class: "meta" }, "近 7 天還沒有判讀結果。");
    const src = { report: "人工", webcam: "影像", webcam_sea: "影像", webcam_glaze: "影像" };
    return h("div", { class: "scroll" }, h("table", { class: "metrics left2" },
      h("thead", {}, h("tr", {}, ["時段", "地點", "現象", "結果", "來源"].map((t) => h("th", {}, t)))),
      h("tbody", {}, rows.map((r) => h("tr", {}, h("td", {}, r.target_key), h("td", {}, r.site), h("td", {}, P[r.phenomenon] || r.phenomenon),
        h("td", {}, r.occurred ? `有（${r.grade ?? "?"} 級）` : "沒有"),
        h("td", {}, `${src[r.source] || r.source}${r.annotator ? `・${r.annotator}` : ""}`))))));
  }

  function backgroundView(bg) {
    if (!bg) return null;
    const members = Object.entries(bg.members || {}).map(([m, s]) => h("tr", {},
      h("td", {}, MEMBER[m] || m), h("td", {}, s.active ? "已納入預測" : "背景試跑"), h("td", {}, s.n),
      h("td", {}, s.brier_without ?? "—"), h("td", {}, s.brier_with ?? "—"),
      h("td", {}, s.diff_ci && s.diff_ci.length ? `${s.diff_ci[0]} ~ ${s.diff_ci[1]}` : "—")));
    const wrf = bg.cwa_wrf || {};
    const obs = bg.cwa_obs || {};
    const town = bg.cwa_town || {};
    const aux = Object.entries(bg.aux || {}).map(([fam, a]) => h("li", {}, `${fam}：`,
      !a ? "尚未開始比較" : a.chosen ? `已採用（${a.n_windows} 窗，Brier 差 ${a.diff_ci.map((x) => x.toFixed(4)).join(" ~ ")}）` : (a.reason || "未採用")));
    const obsSites = Object.entries(obs.sites || {}).map(([site, roles]) => h("li", {}, `${site}：`,
      Object.entries(roles).map(([role, v]) => `${{ near: "最近", up: "同高度以上", down: "山下" }[role] || role} ${v.name}（${v.elev_m ?? "?"} m，${v.distance_km} km）濕度 ${v.rh ?? "—"}%`).join("；")));
    return h("div", {},
      h("div", { class: "scroll" }, h("table", { class: "metrics left2" },
        h("thead", {}, h("tr", {}, ["成員", "狀態", "已標註窗", "Brier（不含）", "Brier（含）", "差異 95% 區間"].map((t) => h("th", {}, t)))),
        h("tbody", {}, members))),
      h("p", { class: "meta" }, "背景成員要在至少 30 個已標註窗上、加入後 Brier 分數 95% 區間低於 0，才會納入公開的預測。"),
      h("p", {}, wrf.init_local ? `氣象署 WRF 3 km：初始時間 ${wrf.init_local.replace("T", " ").slice(0, 16)}，雲量${wrf.cloud_source === "model" ? "取自模式" : "由濕度推估"}，預報時間 ${(wrf.hours || []).join("、")} 小時`
          + (wrf.download_s != null ? `；下載 ${wrf.files} 個檔 ${(wrf.bytes / 1e6).toFixed(0)} MB 花 ${wrf.download_s} 秒，解碼 ${wrf.extract_s} 秒（格點 ${wrf.grid_type || "?"}、${wrf.grid_points ? wrf.grid_points.toLocaleString() : "?"} 點、${wrf.packing || "?"}）` : "")
        : `氣象署 WRF 3 km：尚未取得${bg.cwa_wrf_error ? `（${bg.cwa_wrf_error.error}）` : ""}`),
      wrf.init_local && bg.cwa_wrf_error && bg.cwa_wrf_error.init > wrf.init
        ? h("p", { class: "meta" }, `較新的一次（${new Date(bg.cwa_wrf_error.init * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC）沒有取得：${bg.cwa_wrf_error.error}`) : null,
      bg.cwa_key ? null : h("p", { class: "meta" }, "沒有設定 CWA_API_KEY：測站觀測與鄉鎮預報暫停。"),
      obsSites.length ? h("details", {}, h("summary", {}, `氣象署測站（${obs.stations} 站，${(obs.fetched_local || "").slice(11, 16)}）`), h("ul", {}, obsSites)) : null,
      town.sites ? h("p", { class: "meta" }, `鄉鎮預報：${Object.entries(town.sites).map(([k, v]) => `${k}→${v}`).join("、")}`) : null,
      town.errors && Object.keys(town.errors).length ? h("p", { class: "meta" }, `鄉鎮預報沒取得：${Object.entries(town.errors).map(([k, v]) => `${k}（${v}）`).join("、")}`) : null,
      h("h4", {}, "校準加入背景特徵"), h("ul", {}, aux));
  }

  async function render() {
    const box = document.getElementById("ops-body");
    if (!box) return;
    let m, review, cands, sites;
    try {
      [m, review, sites] = await Promise.all([json("data/metrics.json"), json("data/review.json").catch(() => ({ items: [] })),
        json("data/sites.json").catch(() => [])]);
      cands = await json("data/candidates.json").catch(() => null);
    } catch (e) {
      box.textContent = `資料載入失敗：${e.message}`;
      return;
    }
    const im = m.imagery || {};
    const repo = m.repo || {};
    if (!viewKey && im.thumbs_enabled) {
      const saved = store(true);
      if (saved) {
        try { viewKey = await unlock(im, saved); } catch (e) { store(false, null); }
      }
    }
    box.replaceChildren(...[
      keyBox(im, render),
      h("h3", { class: "sub-h" }, "抽查：判讀器最沒把握的時段"),
      reviewView(review, repo),
      h("h3", { class: "sub-h" }, "最近的判讀結果"),
      recentView(im),
      h("h3", { class: "sub-h" }, "鏡頭"),
      approvedView(im, repo),
      candidatesView(cands, sites, repo),
      h("h3", { class: "sub-h" }, "背景資料（氣象署、meteoblue）"),
      backgroundView(m.background),
      repo.url ? null : h("p", { class: "meta" }, "網站不在 GitHub Actions 中建置，無法產生 issue 連結。")
    ].filter(Boolean));
  }

  render();
})();
