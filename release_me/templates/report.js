/* Release Me report page. Renders the findings, drives the player and records the reviewer's
   decisions and sign-offs through the review API. All text goes in via textContent: nothing
   from the report (titles, evidence, source URLs) is ever parsed as HTML. */
(() => {
  "use strict";

  const data = JSON.parse(document.getElementById("report-data").textContent);
  const { report, rules, urls, icons } = data;
  const CATS = data.categories; // [{id, label}] in display order
  const CAT_ICON = { logos: "tag", unidentified: "badge-question-mark", people: "users", children: "baby", artwork: "image",
                     audio: "audio-lines", other: "shield-alert" };
  const BUCKET_RANK = { action_required: 0, needs_review: 1, cleared: 2 };
  const BUCKET_TEXT = { action_required: "Action required", needs_review: "Needs review", cleared: "Cleared" };
  const BUCKET_CLASS = { action_required: "action", needs_review: "review", cleared: "clear" };
  const SCAN_TEXT = { uncleared: "Uncleared", needs_review: "Needs review",
                      likely_cleared: "Likely cleared", not_required: "Not required" };
  const SCAN_REASON = { uncleared: "No release on file", needs_review: "Check by eye",
                        likely_cleared: "Matches a release", not_required: "No clearance needed" };
  const TIMES_SHOWN = 8;
  const BOX_WINDOW_S = 1.0; // a detection is drawn while playback is within this of its sample time
  const PAGE_SIZE = 40;
  const IDENTITY_KEY = "release-me-reviewer";
  const SELECT_KEY = `release-me-selected-${report.job_id}`;

  let review = data.review;
  const reviewEnabled = data.review_enabled;
  const state = { cat: "all", status: "all", q: "", selected: null, showBoxes: true, limit: PAGE_SIZE, t: 0, visibleIds: new Set(), point: null };
  const duration = report.media.duration_s || 0;
  const findings = report.findings;
  const byId = new Map(findings.map(f => [f.finding_id, f]));
  const video = document.getElementById("player");
  const still = document.getElementById("still");

  // ---------------------------------------------------------------- helpers
  const $ = (sel, root = document) => root.querySelector(sel);
  const pad = (n) => String(n).padStart(2, "0");
  const tc = (s) => {
    const t = Math.max(0, Math.floor(s));
    return `${pad(Math.floor(t / 3600))}:${pad(Math.floor((t % 3600) / 60))}:${pad(t % 60)}`;
  };
  const tickLabel = (s) => {
    const t = Math.round(s);
    return t >= 3600 ? `${Math.floor(t / 3600)}:${pad(Math.floor((t % 3600) / 60))}:${pad(t % 60)}`
                    : `${pad(Math.floor(t / 60))}:${pad(t % 60)}`;
  };
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const when = (iso) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

  function h(tag, props = {}, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "on") for (const [ev, fn] of Object.entries(v)) node.addEventListener(ev, fn);
      else if (k.startsWith("aria-") || k.startsWith("data-") || k === "role" || k === "type" || k === "for") node.setAttribute(k, v);
      else node[k] = v;
    }
    const add = (c) => {
      if (c === null || c === undefined || c === false) return;
      if (Array.isArray(c)) c.forEach(add);
      else node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    };
    kids.forEach(add);
    return node;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  function icon(name) {
    // `icons` holds constant markup shipped with the page (release_me/icons.py), never report data.
    const doc = new DOMParser().parseFromString(
      `<svg xmlns="${SVG_NS}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ` +
      `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name]}</svg>`, "image/svg+xml");
    return document.importNode(doc.documentElement, true);
  }

  // A frame index is the only thing ever appended to the frame URL, so accept nothing else.
  const frameUrl = (f) => {
    const n = f.attributes.thumbnail_frame;
    return urls.frames && /^\d+$/.test(n || "") ? urls.frames + n : null;
  };
  const bucketOf = (f) => review.buckets[f.finding_id];
  const catOf = (f) => review.categories[f.finding_id];
  const startOf = (f) => (f.appearances.length ? f.appearances[0].start_s : 0);
  const screenTime = (f) => f.appearances.reduce((sum, a) => sum + a.end_s - a.start_s, 0);
  const visitsOf = (f) => data.visits[f.finding_id] || [];
  // A face has no confidence of its own: only a match to a release does.
  const showsConfidence = (f) => f.finding_type !== "person" || Boolean(f.release_match);
  const seconds = (s) => (s >= 90 ? `${Math.round(s / 60)} min` : s < 1 ? "under a second" : `${Math.round(s)} s`);
  function seenText(f) {
    const n = visitsOf(f).length;
    if (!n) return "No timecode";
    return `On screen ${seconds(screenTime(f))} · ${n === 1 ? "once" : `${n} separate times`} · first at ${tc(startOf(f))}`;
  }
  const catLabel = (id) => CATS.find(c => c.id === id).label;
  const overviewRow = (id) => review.overview.categories.find(c => c.category === id);
  const isSigned = (id) => Boolean(overviewRow(id).signoff);

  function topFlag(f) {
    const order = { high: 0, warn: 1, info: 2 };
    return [...f.flags].sort((a, b) => order[a.severity] - order[b.severity])[0];
  }

  // ---------------------------------------------------------------- reviewer identity
  function savedReviewer() {
    try {
      const v = JSON.parse(localStorage.getItem(IDENTITY_KEY));
      if (!v || !v.name || !v.initials) return null;
      return !data.signed_in_as || v.name === data.signed_in_as ? v : null; // someone else used this computer
    } catch { return null; }
  }
  // Signed in, the name is the account's and only the initials are asked for.
  const withName = (v) => (data.signed_in_as ? { ...v, name: data.signed_in_as } : v);
  function saveReviewer(v) {
    try { localStorage.setItem(IDENTITY_KEY, JSON.stringify({ name: v.name, initials: v.initials })); } catch { /* private mode */ }
    renderAvatar();
  }
  function identityProblem(typed) {
    const v = withName(typed);
    if (v.name.length < 2 || v.name.length > 80) return "Enter your full name.";
    if (!/^[A-Za-z]{2,5}$/.test(v.initials)) return "Initials must be 2-5 letters.";
    return "";
  }
  async function ensureReviewer() {
    const have = savedReviewer();
    if (have) return have;
    const typed = await ask({
      title: data.signed_in_as ? "Your initials" : "Who is reviewing?",
      intro: "Your name and initials are recorded against every decision and sign-off.",
      fields: identityFields(), submit: "Continue", validate: identityProblem,
    });
    if (!typed) return null;
    const v = withName(typed);
    saveReviewer(v);
    return { name: v.name, initials: v.initials.toUpperCase() };
  }
  function identityFields() {
    const have = savedReviewer() || { name: "", initials: "" };
    return [
      ...(data.signed_in_as ? []
        : [{ name: "name", label: "Full name", value: have.name, type: "text", autocomplete: "name" }]),
      { name: "initials", label: "Initials", value: have.initials, type: "text", maxLength: 5 },
    ];
  }

  // ---------------------------------------------------------------- dialog
  function ask({ title, intro, fields, submit, validate }) {
    return new Promise((resolve) => {
      const dlg = $("#dlg");
      const inputs = {};
      const form = h("form", { method: "dialog" }, h("h2", {}, title), intro ? h("p", {}, intro) : null);
      for (const f of fields) {
        const id = `dlg-${f.name}`;
        let control;
        if (f.type === "checkbox") {
          control = h("input", { type: "checkbox", id });
          form.append(h("label", { class: "check", for: id }, control, f.label));
        } else {
          control = f.type === "textarea"
            ? h("textarea", { id, value: f.value || "", maxLength: f.maxLength || 2000 })
            : h("input", { type: "text", id, value: f.value || "", maxLength: f.maxLength || 80,
                           autocomplete: f.autocomplete || "off" });
          form.append(h("label", { for: id }, f.label), control);
        }
        inputs[f.name] = control;
      }
      const error = h("div", { class: "form-error", role: "alert" });
      let result = null;
      const cancel = h("button", { type: "button", class: "secondary", on: { click: () => dlg.close() } }, "Cancel");
      form.append(error, h("div", { class: "actions" }, cancel, h("button", { type: "submit", class: "primary" }, submit)));
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        const values = {};
        for (const f of fields) {
          values[f.name] = f.type === "checkbox" ? inputs[f.name].checked : inputs[f.name].value.trim();
        }
        const problem = validate ? validate(values) : "";
        if (problem) { error.textContent = problem; return; }
        result = values;
        dlg.close();
      });
      dlg.addEventListener("close", () => { dlg.replaceChildren(); resolve(result); }, { once: true });
      dlg.replaceChildren(form);
      dlg.showModal();
      const first = form.querySelector("input, textarea");
      if (first) first.focus();
    });
  }

  // ---------------------------------------------------------------- API
  async function post(path, body) {
    const resp = await fetch(`${urls.review}/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (resp.ok) return resp.json();
    let message = `Request failed (${resp.status}).`;
    try {
      const { detail } = await resp.json();
      if (typeof detail === "string") message = detail;
      else if (Array.isArray(detail) && detail.length) message = String(detail[0].msg).replace(/^Value error, /, "");
    } catch { /* keep the generic message */ }
    throw new Error(message);
  }

  // ---------------------------------------------------------------- filtering
  function visible() {
    const q = state.q.toLowerCase();
    const only = state.point === null ? null : new Set(data.key_points[state.point].finding_ids);
    return findings.filter(f => (!only || only.has(f.finding_id)) &&
      (state.cat === "all" || catOf(f) === state.cat)
      && (state.status === "all" || bucketOf(f) === state.status)
      && (!q || `${f.label} ${f.finding_type} ${JSON.stringify(f.attributes)}`.toLowerCase().includes(q)));
  }
  const SEVERITY_RANK = { high: 0, warn: 1, info: 2 };
  const severityOf = (f) => { const flag = topFlag(f); return flag ? SEVERITY_RANK[flag.severity] : 1; };
  const byQueue = (a, b) => BUCKET_RANK[bucketOf(a)] - BUCKET_RANK[bucketOf(b)] || severityOf(a) - severityOf(b)
    || screenTime(b) - screenTime(a);
  const byStart = (a, b) => startOf(a) - startOf(b);

  // ---------------------------------------------------------------- render: header, tiles, tabs
  function renderKeyPoints() {
    const list = $("#keypoints");
    list.replaceChildren();
    if (!data.key_points.length) list.append(h("li", { class: "mini" }, "Nothing in this programme needs attention from the scan."));
    data.key_points.forEach((p, i) => list.append(h("li", {}, h("button", {
      type: "button", class: `keypoint ${p.severity}`, "aria-pressed": String(state.point === i),
      on: { click: () => {
        state.point = state.point === i ? null : i;
        state.cat = "all"; state.status = "all"; state.limit = PAGE_SIZE;
        renderAll();
      } },
    }, h("span", { class: "kdot" }), h("span", {}, p.text)))));
  }

  function renderPills() {
    const pill = $("#review-pill");
    if (!reviewEnabled) { pill.hidden = true; return; }
    const signed = review.overview.categories.filter(c => c.signoff && !c.signoff_stale).length;
    const done = review.overview.complete;
    pill.className = `pill ${done ? "green" : "amber"}`;
    pill.replaceChildren(icon(done ? "check-check" : "pen-line"),
      done ? "Review complete" : `Review: ${signed} of ${CATS.length} signed`);
    $("#pdf-label").textContent = done ? "Download PDF" : "Download draft PDF";
  }

  function renderAvatar() {
    const who = savedReviewer();
    const avatar = $("#avatar");
    avatar.textContent = who ? who.initials.toUpperCase() : "?";
    avatar.setAttribute("aria-label", who ? `Reviewer ${who.name}. Change reviewer` : "Set reviewer");
  }

  function renderMetrics() {
    const o = review.overview;
    const counts = { all: o.total, action_required: o.action_required, needs_review: o.needs_review, cleared: o.cleared };
    document.querySelectorAll(".metric").forEach((m) => {
      m.querySelector(".metric-num").textContent = counts[m.dataset.status];
      m.classList.toggle("selected", m.dataset.status === state.status);
      m.setAttribute("aria-pressed", String(m.dataset.status === state.status));
    });
  }

  function renderTabs() {
    const tabs = $("#tabs");
    tabs.replaceChildren();
    const make = (id, label, ic, count, signed) => {
      const active = state.cat === id;
      tabs.append(h("button", {
        class: `cat${active ? " active" : ""}`, role: "tab", "aria-selected": String(active),
        on: { click: () => { state.cat = id; state.point = null; state.limit = PAGE_SIZE; renderAll(); } },
      }, icon(ic), label, count !== null ? h("span", { class: "catcount" }, count) : null,
      signed ? h("span", { class: "signed", title: "Signed off" }, icon("circle-check")) : null));
    };
    make("all", "All findings", "layers", null, false);
    for (const c of CATS) {
      const row = overviewRow(c.id);
      make(c.id, c.label, CAT_ICON[c.id], row.total, Boolean(row.signoff) && !row.signoff_stale);
    }
  }

  // ---------------------------------------------------------------- render: timeline
  function renderTimeline() {
    const lanes = $("#lanes");
    lanes.replaceChildren(h("div", { class: "needle", id: "needle" }));
    const list = visible();
    state.visibleIds = new Set(list.map(f => f.finding_id));
    const shown = CATS.filter(c => list.some(f => catOf(f) === c.id));
    for (const c of shown) {
      const track = h("div", { class: "track", on: { click: (e) => {
        if (e.target !== track) return;
        const r = track.getBoundingClientRect();
        seek(((e.clientX - r.left) / r.width) * duration);
      } } });
      for (const f of list.filter(x => catOf(x) === c.id)) {
        for (const a of f.appearances) {
          const mark = h("button", {
            type: "button",
            class: `mark cat-${c.id}${bucketOf(f) === "cleared" ? " done" : ""}${state.selected === f.finding_id ? " sel" : ""}`,
            "aria-label": `${f.label}, ${tc(a.start_s)}`,
            on: { click: (e) => { e.stopPropagation(); select(f.finding_id, a.start_s); } },
          });
          mark.style.left = `${(a.start_s / duration) * 100}%`;
          mark.style.width = `${Math.max(((a.end_s - a.start_s) / duration) * 100, 0)}%`;
          track.append(mark);
        }
      }
      lanes.append(h("div", { class: "lane" }, h("span", { class: "lane-text" }, c.label), track));
    }
    $("#timeline-label").textContent = `${list.length} finding${list.length === 1 ? "" : "s"}`;
    renderTime();
  }

  function renderTicks() {
    const ticks = $("#ticks");
    ticks.replaceChildren();
    for (let i = 0; i <= 4; i++) ticks.append(h("span", {}, tickLabel((duration * i) / 4)));
  }

  // ---------------------------------------------------------------- render: player state
  const allBoxes = findings.flatMap(f => f.boxes.map(b => ({ t: b.t_s, x: b.x, y: b.y, w: b.w, h: b.h, fid: f.finding_id })))
    .sort((a, b) => a.t - b.t);
  function lowerBound(t) {
    let lo = 0, hi = allBoxes.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (allBoxes[mid].t < t) lo = mid + 1; else hi = mid; }
    return lo;
  }

  function renderTime() {
    const t = clamp(state.t, 0, duration || 0);
    const needle = $("#needle");
    if (needle) needle.style.setProperty("--p", duration ? t / duration : 0);
    $("#tc-now").textContent = tc(t);
    if (!video) return;
    const layer = $("#boxes");
    layer.replaceChildren();
    const ids = state.showBoxes ? state.visibleIds : new Set(state.selected ? [state.selected] : []);
    for (let i = lowerBound(t - BOX_WINDOW_S); i < allBoxes.length && allBoxes[i].t <= t + BOX_WINDOW_S; i++) {
      const b = allBoxes[i];
      if (!ids.has(b.fid)) continue;
      const f = byId.get(b.fid);
      const el = h("div", { class: `bbox cat-${catOf(f)}${b.fid === state.selected ? " sel" : ""}` }, h("span", {}, f.label));
      Object.assign(el.style, { left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` });
      layer.append(el);
    }
  }

  function renderSelectedNote() {
    const f = state.selected ? byId.get(state.selected) : null;
    $("#sel-title").textContent = f ? f.label : "Nothing selected";
    $("#sel-meta").textContent = f
      ? `${catLabel(catOf(f))} · ${seenText(f)}`
      : "Select a marker or a finding to review";
    if (still && f && frameUrl(f)) {
      still.src = frameUrl(f);
      still.alt = `Frame for ${f.label}`;
    }
  }

  // ---------------------------------------------------------------- render: findings list
  function renderList() {
    const list = visible().sort(byQueue);
    const box = $("#findings");
    box.replaceChildren();
    if (!list.length) box.append(h("div", { class: "empty" }, "No findings match the current filters."));
    for (const f of list.slice(0, state.limit)) {
      const b = bucketOf(f);
      const flag = topFlag(f);
      const decided = review.decisions[f.finding_id];
      const status = decided && b === "cleared" ? `Cleared · ${decided.initials}` : BUCKET_TEXT[b];
      box.append(h("button", {
        type: "button", class: `finding${state.selected === f.finding_id ? " active" : ""}`,
        "aria-pressed": String(state.selected === f.finding_id),
        on: { click: () => select(f.finding_id) },
      },
      h("span", { class: `findingtype cat-${catOf(f)}` }, icon(CAT_ICON[catOf(f)])),
      h("span", { class: "ftext" },
        h("div", { class: "ftitle" }, f.label),
        h("div", { class: "fmeta" }, catLabel(catOf(f)), "·",
          flag && rules[flag.rule_id] ? rules[flag.rule_id].title : SCAN_REASON[f.clearance],
          h("span", { class: "ftime" }, tc(startOf(f)))),
        h("div", { class: `fstatus ${BUCKET_CLASS[b]}` }, h("span", { class: "sdot" }), status))));
    }
    const more = list.length > state.limit;
    $("#showing").textContent = `Showing ${Math.min(list.length, state.limit)} of ${list.length} finding${list.length === 1 ? "" : "s"}`;
    const btn = $("#more");
    btn.hidden = !more;
    $("#count").textContent = `${list.length} item${list.length === 1 ? "" : "s"}`;
  }

  // ---------------------------------------------------------------- render: detail and decision
  function actionCopy(f) {
    if (catOf(f) === "children") {
      return ["Confirm the age, context and identifiability",
        "A reviewer should confirm the age, context, identifiability and whether guardian permission is required. "
        + "No age or legal requirement is established by the scan."];
    }
    if (catOf(f) === "logos" && f.clearance === "needs_review" && !f.attributes.grouped) {
      return f.attributes.brand_kind === "sign"
        ? ["Check for undue prominence",
          "This wording is in more than one camera shot. If it is a business or product name, decide whether it is "
          + "justified, or cover it in some shots. If it is ordinary wording, clear it with a note."]
        : ["Cover it or clear it",
          "Blur or cover this brand before delivery, or clear it with a note saying why it is justified."];
    }
    if (f.finding_type === "location" && f.clearance === "needs_review") {
      return ["Confirm where this was filmed",
        "This is a suggestion from the picture, not a fact. The percentage is Google's own score for the match. "
        + "Check it against the production's records, then clear it or mark it for action."];
    }
    if (catOf(f) === "unidentified" && f.clearance === "needs_review") {
      return ["Work out whose badge this is",
        "Nothing in the scan could name it. If it is a brand, cover it or clear it with a note. If it is not a badge "
        + "or logo at all, clear it."];
    }
    return {
      uncleared: ["No clearance found",
        "Obtain a release or licence, or remove or obscure this before delivery. The scan does not establish a legal requirement."],
      needs_review: ["Confirm the match and editorial justification",
        "The scan found some supporting evidence but not enough to clear this on its own. A reviewer decides."],
      likely_cleared: ["Confirm and clear",
        "The scan found supporting evidence. Check it, then clear the finding or mark it for action."],
      not_required: ["Confirm nothing is needed",
        "The scan found nothing that needs clearance. A reviewer confirms."],
    }[f.clearance];
  }

  function safeLink(url) {
    if (url && /^https?:\/\//i.test(url)) {
      return [" ", h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, "source")];
    }
    return url ? [" ", h("code", {}, url)] : [];
  }

  function renderDetail() {
    const box = $("#resolution");
    box.replaceChildren();
    const f = state.selected ? byId.get(state.selected) : null;
    if (!f) {
      box.append(h("div", { class: "resolution-label" }, "RECOMMENDED ACTION"),
        h("p", {}, "Select a finding to see the evidence and the next step."));
      $("#detail").replaceChildren();
      return;
    }
    const [title, copy] = actionCopy(f);
    box.append(h("div", { class: "resolution-label" }, "RECOMMENDED ACTION"), h("h3", {}, title),
      h("p", {}, copy, ` Scan rating: ${SCAN_TEXT[f.clearance]}${
        showsConfidence(f) ? `, ${Math.round(f.confidence * 100)}% confidence` : ""}.`));
    if (reviewEnabled) box.append(...[decisionControls(f), mergeControls(f)].filter(Boolean));

    const d = h("div", {});
    if (frameUrl(f)) d.append(h("img", { src: frameUrl(f), alt: `Frame for ${f.label}`, loading: "lazy" }));
    const flagItem = x => h("li", {}, h("span", { class: `badge ${x.severity}` }, x.rule_id), x.message,
      rules[x.rule_id] ? h("span", { class: "clause" }, `${rules[x.rule_id].title} · ${rules[x.rule_id].source}`) : null);
    const flags = [...f.flags].sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity]);
    const main = flags.filter(x => x.severity !== "info");
    if (main.length) d.append(h("h4", {}, "Why it is flagged"), h("ul", { class: "flaglist" }, main.map(flagItem)));
    const chip = ([from, to]) => h("button", { type: "button", class: "timechip", on: { click: () => seek(from) } },
      Math.floor(to) > Math.floor(from) ? `${tc(from)} – ${tc(to)}` : tc(from));
    const seen = visitsOf(f);
    d.append(h("h4", {}, "When it is seen"), h("p", {}, seenText(f)),
      h("div", { class: "times" }, seen.slice(0, TIMES_SHOWN).map(chip)));
    if (seen.length > TIMES_SHOWN) {
      d.append(h("details", {}, h("summary", {}, `${seen.length - TIMES_SHOWN} more times`),
        h("div", { class: "times" }, seen.slice(TIMES_SHOWN).map(chip))));
    }
    if (f.release_match) {
      d.append(h("h4", {}, "Release match"),
        h("div", {}, `${f.release_match.full_name} (${f.release_match.release_id}) · ${Math.round(f.release_match.confidence * 100)}%`));
    }
    const ev = [...f.evidence, ...(f.release_match ? f.release_match.evidence : [])];
    if (ev.length) d.append(h("h4", {}, "Evidence"), h("ul", {}, ev.map(e => h("li", {}, e.detail, safeLink(e.source_url)))));
    if (f.alternative_matches.length) {
      d.append(h("h4", {}, "Alternative matches"), h("ul", {}, f.alternative_matches.map(m =>
        h("li", {}, `${m.full_name} (${m.release_id}) — ${Math.round(m.confidence * 100)}%`))));
    }
    const notes = flags.filter(x => x.severity === "info");
    const attrs = Object.entries(f.attributes).filter(([k]) => k !== "thumbnail_frame");
    if (notes.length || attrs.length) {
      const dl = h("dl", { class: "kv" });
      attrs.forEach(([k, v]) => dl.append(h("dt", {}, k.replaceAll("_", " ")), h("dd", {}, v)));
      d.append(h("details", {}, h("summary", {}, "Technical details"),
        notes.length ? h("ul", { class: "flaglist" }, notes.map(flagItem)) : null, dl));
    }
    $("#detail").replaceChildren(d);
  }

  function decisionControls(f) {
    const cat = catOf(f);
    const wrap = h("div", {});
    if (isSigned(cat)) {
      wrap.append(h("p", {}, `${catLabel(cat)} is signed off. Re-open it in the sign-off section to change this decision.`));
    } else {
      const needsNote = review.clear_needs_note.includes(f.finding_id);
      const note = h("textarea", { id: "note", maxLength: 2000, "aria-label": "Reviewer note",
        placeholder: needsNote ? "A note is required to clear this finding." : "Note (optional when clearing)" });
      const error = h("div", { class: "form-error", role: "alert" });
      const submit = async (decision) => {
        error.textContent = "";
        const who = await ensureReviewer();
        if (!who) return;
        try {
          review = await post("decisions", { finding_id: f.finding_id, decision, note: note.value, reviewer: who });
          renderAll();
        } catch (e) { error.textContent = e.message; }
      };
      wrap.append(note, h("div", { class: "decision-buttons" },
        h("button", { type: "button", class: "secondary", on: { click: () => submit("cleared") } }, icon("circle-check"), "Clear finding"),
        h("button", { type: "button", class: "secondary warn", on: { click: () => submit("action_required") } }, icon("circle-alert"), "Action required")),
      error);
    }
    const last = review.decisions[f.finding_id];
    if (last) {
      wrap.append(h("div", { class: "decided" }, h("strong", {}, last.decision === "cleared" ? "Cleared" : "Marked action required"),
        ` by ${last.reviewer} (${last.initials}) · ${when(last.decided_at)}`, last.note ? h("div", {}, `“${last.note}”`) : null));
    }
    return wrap;
  }

  // Two person findings the reviewer says are one person. The server merges them and records why;
  // the page is then reloaded so every list, count and the player markers show the merged view.
  function mergeControls(f) {
    if (f.finding_type !== "person" || isSigned(catOf(f))) return null;
    const wrap = h("div", { class: "merge" }, h("h4", {}, "Is this the same person as another finding?"));
    const error = h("div", { class: "form-error", role: "alert" });
    const reload = () => {
      try { sessionStorage.setItem(SELECT_KEY, f.finding_id); } catch { /* private mode */ }
      location.reload();
    };
    const run = async (path, body) => {
      error.textContent = "";
      const who = await ensureReviewer();
      if (!who) return;
      try { review = await post(path, { ...body, reviewer: who }); reload(); } catch (e) { error.textContent = e.message; }
    };
    const others = findings.filter(g => g.finding_type === "person" && g.finding_id !== f.finding_id && !isSigned(catOf(g)));
    if (others.length) {
      const pick = h("select", { "aria-label": "Merge with" }, h("option", { value: "" }, "Choose another person…"),
        others.sort(byStart).map(g => h("option", { value: g.finding_id }, `${g.label} · ${tc(startOf(g))} · ${BUCKET_TEXT[bucketOf(g)]}`)));
      const why = h("input", { type: "text", maxLength: 2000, "aria-label": "Reason", placeholder: "Why are they the same person?" });
      wrap.append(h("div", { class: "merge-row" }, pick, why,
        h("button", { type: "button", class: "secondary", on: { click: () => {
          if (!pick.value) { error.textContent = "Choose which finding to merge into this one."; return; }
          run("merges", { keep_id: f.finding_id, absorb_id: pick.value, reason: why.value });
        } } }, "Merge")));
    }
    const from = (f.attributes.merged_from || "").split(",").map(x => x.trim()).filter(Boolean);
    if (from.length) {
      wrap.append(h("div", { class: "merged-from" }, "Merged from: ", from.map(id =>
        h("span", { class: "merged-chip" }, id, " ",
          h("button", { type: "button", class: "linklike", on: { click: async () => {
            const reason = await ask({ title: "Separate these findings", intro: "They will be two findings again, and both need a fresh decision.",
              fields: [{ name: "reason", label: "Why are they different people?", type: "textarea" }], submit: "Separate",
              validate: (v) => (v.reason ? "" : "Give a reason.") });
            if (reason) run("unmerge", { finding_id: id, reason: reason.reason });
          } } }, "separate")))));
    }
    wrap.append(error, h("div", { class: "mini" }, "Merging keeps every flag from both, takes the stricter clearance, and clears both decisions. It can be undone."));
    return wrap;
  }

  // ---------------------------------------------------------------- render: sign-off and audit
  function renderSignoff() {
    if (!reviewEnabled) return;
    const box = $("#signoff");
    box.replaceChildren();
    const o = review.overview;
    const signed = o.categories.filter(c => c.signoff && !c.signoff_stale).length;
    box.append(h("div", { class: "panelhead" }, h("div", {}, h("h2", {}, "Reviewer sign-off"),
      h("div", { class: "mini" }, "Initial and sign each category once you are happy with it")),
      h("span", { class: `pill ${o.complete ? "green" : "amber"}` }, `${signed} of ${CATS.length} signed`)));
    if (o.complete) box.append(h("div", { class: "done-banner" }, "Every category is signed off. The PDF is now the final report."));
    for (const c of o.categories) {
      const open = c.action_required + c.needs_review;
      const info = c.signoff
        ? h("div", { class: c.signoff_stale ? "signed-by stale" : "signed-by" },
            c.signoff_stale ? "Signed before this list of findings changed. Re-open and sign again."
              : `Signed ${c.signoff.initials} · ${c.signoff.reviewer} · ${when(c.signoff.signed_at)}`)
        : h("div", { class: "counts" }, open ? `${open} still to resolve` : "Ready to sign");
      const button = c.signoff
        ? h("button", { type: "button", class: "secondary", on: { click: () => reopen(c) } }, icon("rotate-ccw"), "Re-open")
        : h("button", { type: "button", class: "primary", disabled: !c.signable, on: { click: () => signOff(c) },
            title: c.signable ? "" : `Resolve ${open} finding${open === 1 ? "" : "s"} first` }, icon("pen-line"), "Sign off");
      box.append(h("div", { class: "signrow" },
        h("span", { class: `findingtype cat-${c.category}` }, icon(CAT_ICON[c.category])),
        h("div", {}, h("strong", {}, c.label), h("div", { class: "counts" },
          `${c.total} finding${c.total === 1 ? "" : "s"} · ${c.action_required} action · ${c.needs_review} to review · ${c.cleared} cleared`), info),
        h("div", { class: "signbtns" }, button)));
    }
  }

  async function signOff(c) {
    const typed = await ask({
      title: `Sign off ${c.label}`,
      intro: `${c.total} finding${c.total === 1 ? "" : "s"} in this category. Your name and initials are recorded with the time.`,
      fields: [...identityFields(), { name: "confirm", type: "checkbox",
        label: `I have reviewed ${c.total === 0 ? "this category and there is nothing in it" : `all ${c.total} finding${c.total === 1 ? "" : "s"} in ${c.label}`}, and I am happy with it.` }],
      submit: "Sign off",
      validate: (x) => identityProblem(x) || (x.confirm ? "" : "Tick the box to confirm."),
    });
    if (!typed) return;
    const v = withName(typed);
    saveReviewer(v);
    await act("signoffs", { category: c.category, confirm: v.confirm, reviewer: { name: v.name, initials: v.initials } });
  }

  async function reopen(c) {
    const typed = await ask({
      title: `Re-open ${c.label}`, intro: "The sign-off is removed and the reason is kept in the audit trail.",
      fields: [...identityFields(), { name: "reason", type: "textarea", label: "Reason" }],
      submit: "Re-open",
      validate: (x) => identityProblem(x) || (x.reason ? "" : "Give a reason."),
    });
    if (!typed) return;
    const v = withName(typed);
    saveReviewer(v);
    await act("reopen", { category: c.category, reason: v.reason, reviewer: { name: v.name, initials: v.initials } });
  }

  async function act(path, body) {
    try { review = await post(path, body); renderAll(); }
    catch (e) { await ask({ title: "Not done", intro: e.message, fields: [], submit: "OK" }); }
  }

  function renderAudit() {
    if (!reviewEnabled) return;
    const body = $("#audit-body");
    body.replaceChildren();
    $("#audit-count").textContent = `${review.audit.length} event${review.audit.length === 1 ? "" : "s"}`;
    if (!review.audit.length) { body.append(h("div", { class: "empty" }, "Nothing recorded yet.")); return; }
    body.append(h("table", {}, h("thead", {}, h("tr", {}, ["When", "Who", "Action", "Target", "Detail"].map(x => h("th", {}, x)))),
      h("tbody", {}, [...review.audit].reverse().map(e => h("tr", {}, h("td", {}, when(e.at)),
        h("td", {}, `${e.reviewer} (${e.initials})`), h("td", {}, e.action), h("td", {}, e.target), h("td", {}, e.detail))))));
  }

  // ---------------------------------------------------------------- selection and playback
  function select(id, atTime) {
    state.selected = id;
    const f = byId.get(id);
    seek(atTime !== undefined ? atTime : startOf(f));
    renderList(); renderTimeline(); renderSelectedNote(); renderDetail();
  }

  function seek(t) {
    state.t = clamp(t, 0, duration || 0);
    if (video && Number.isFinite(state.t)) video.currentTime = state.t;
    renderTime();
  }

  function step(dir) {
    const list = visible().sort(byStart);
    const t = state.t;
    const target = dir > 0 ? list.find(f => startOf(f) > t + 0.05) : [...list].reverse().find(f => startOf(f) < t - 0.05);
    if (target) select(target.finding_id);
  }

  function wirePlayer() {
    $("#prev").addEventListener("click", () => step(-1));
    $("#next").addEventListener("click", () => step(1));
    if (!video) return;
    const playBtn = $("#play");
    const syncIcon = () => playBtn.replaceChildren(icon(video.paused ? "play" : "pause"));
    playBtn.addEventListener("click", () => (video.paused ? video.play() : video.pause()));
    let raf = 0;
    const tick = () => { state.t = video.currentTime; renderTime(); if (!video.paused) raf = requestAnimationFrame(tick); };
    video.addEventListener("play", () => { syncIcon(); cancelAnimationFrame(raf); tick(); });
    video.addEventListener("pause", () => { syncIcon(); cancelAnimationFrame(raf); state.t = video.currentTime; renderTime(); });
    video.addEventListener("seeked", () => { state.t = video.currentTime; renderTime(); });
    video.addEventListener("error", () => {
      $("#frame-note").hidden = false;
      $("#frame-note").textContent = "The review copy could not be played in this browser.";
    });
    syncIcon();
  }

  // ---------------------------------------------------------------- wiring and first render
  function renderAll() {
    renderPills(); renderKeyPoints(); renderMetrics(); renderTabs(); renderTimeline(); renderList();
    renderSelectedNote(); renderDetail(); renderSignoff(); renderAudit();
  }

  document.querySelectorAll(".metric").forEach(m => m.addEventListener("click", () => {
    state.status = state.status === m.dataset.status ? "all" : m.dataset.status;
    state.point = null; state.limit = PAGE_SIZE; renderAll();
  }));
  $("#search").addEventListener("input", (e) => { state.q = e.target.value; state.limit = PAGE_SIZE; renderTimeline(); renderList(); });
  $("#more").addEventListener("click", () => { state.limit += PAGE_SIZE; renderList(); });
  const detections = $("#detections");
  if (detections) detections.addEventListener("change", (e) => { state.showBoxes = e.target.checked; renderTime(); });
  $("#export").addEventListener("click", () => {
    const blob = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
    const a = h("a", { href: URL.createObjectURL(blob), download: `release-me-${report.job_id}.json` });
    a.click(); URL.revokeObjectURL(a.href);
  });
  $("#avatar").addEventListener("click", async () => {
    const v = await ask({ title: "Reviewer", intro: "Recorded against every decision and sign-off made in this browser.",
      fields: identityFields(), submit: "Save", validate: identityProblem });
    if (v) saveReviewer(withName(v));
  });

  renderTicks();
  wirePlayer();
  renderAvatar();
  renderAll();
  try {
    const saved = sessionStorage.getItem(SELECT_KEY);
    sessionStorage.removeItem(SELECT_KEY);
    if (saved && byId.has(saved)) select(saved);
  } catch { /* private mode */ }
})();
