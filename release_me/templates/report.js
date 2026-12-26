/* The review screen. "Watch" shows one finding at a time beside the player. "Sign off" shows a whole category at once,
   so many findings can be decided together. "Show data" is what the broadcast clock and the file say. Decisions are
   recorded through the review API. All text goes in via textContent: nothing from the report (titles, evidence, source
   URLs) is ever parsed as HTML. */
(() => {
  "use strict";

  const data = JSON.parse(document.getElementById("report-data").textContent);
  const { report, rules, urls, icons } = data;
  const CATS = data.categories; // [{id, label, not_checked}] in display order
  // What one finding is called, how it is asked about, and the reasons a reviewer gives most often.
  // A reason is only ever a shortcut for typing it: the reviewer picks it and it is recorded as their note.
  const KIND = {
    people: { one: "Person", many: "people", clear: ["Signed release held", "Cannot be recognised", "Passer-by in a public place"],
              act: ["Get a signed release", "Blur the face"] },
    children: { one: "Possible child", many: "possible children", clear: ["Parent or guardian has signed", "This is an adult", "Cannot be recognised"],
                act: ["Get a parent or guardian's consent", "Blur the face"] },
    logos: { one: "Logo", many: "logos", clear: ["Permission held", "Brief and editorially justified", "Not a brand"],
             act: ["Blur or cover it", "Get permission"] },
    unidentified: { one: "Unidentified logo", many: "unidentified logos", clear: ["Not a logo", "Cannot be made out", "Permission held"],
                    act: ["Blur or cover it", "Find out whose it is"] },
    artwork: { one: "Artwork", many: "artworks", clear: ["Permission held", "Incidental, in the background", "Made for the programme"],
               act: ["Get permission", "Find out who made it", "Blur or cover it"] },
    places: { one: "Place", many: "places", clear: ["Location release held", "Filmed from a public place", "This is somewhere else"],
              act: ["Get a location release", "Confirm where this is"] },
    audio: { one: "Music", many: "tracks", clear: ["Licensed", "On the cue sheet"], act: ["Get a licence", "Replace it"] },
    facts: { one: "Fact", many: "facts", clear: ["Checked by the production", "Opinion, not a fact"],
             act: ["Check it with the producer", "Correct or remove it"] },
  };
  const FILTERS = [["all", "All"], ["open", "To check"], ["act", "Needs action"], ["cleared", "Cleared"]];
  const TIMES_SHOWN = 8;
  const LONG_LABEL = 44; // a name longer than this is shown under a general question, not inside it
  const BOX_WINDOW_S = 1.0; // a detection is drawn while playback is within this of its sample time
  const MARK_REACH_PX = 14; // a click this close to a mark on the line opens it
  const SEEK_STEP_S = 5;
  const TOAST_MS = 7000;
  const DATA_VIEW = "show-data"; // its address
  const IDENTITY_KEY = "release-me-reviewer";

  let review = data.review;
  const reviewEnabled = data.review_enabled;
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
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const when = (iso) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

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

  // The photo on the matched person's release form, so a reviewer can compare the two faces.
  const formPhoto = (f) => {
    const id = f.release_match && f.release_match.release_id;
    const entry = id && data.released.find(r => r.id === id);
    if (!entry || !entry.photo || !urls.releases) return null;
    return h("img", { class: "formphoto", src: `${urls.releases}${encodeURIComponent(id)}/photo`, alt: `The photo on ${entry.name}\u2019s release form` });
  };

  // A frame index is the only thing ever appended to the frame URL, so accept nothing else.
  const frameUrl = (f) => {
    const n = f.attributes.thumbnail_frame;
    return urls.frames && /^\d+$/.test(n || "") ? urls.frames + n : null;
  };
  const catOf = (f) => review.categories[f.finding_id];
  // "open" is waiting for a person; "act" is a person's decision that something still has to be done.
  const statusOf = (f) => {
    return { cleared: "cleared", action_required: "act", needs_review: "open" }[review.buckets[f.finding_id]];
  };
  const statusText = (f) => {
    const last = review.decisions[f.finding_id];
    if (last) return last.decision === "cleared" ? `Cleared, ${last.initials}` : "Needs action";
    return statusOf(f) === "cleared" ? "Nothing needed" : "To check";
  };
  // Where the player opens: the scan's clearest view of it, which is often not the first moment it is seen.
  const clearestOf = (f) => report.frame_times[f.attributes.thumbnail_frame] ?? startOf(f);
  const startOf = (f) => (f.appearances.length ? f.appearances[0].start_s : 0);
  const screenTime = (f) => f.appearances.reduce((sum, a) => sum + a.end_s - a.start_s, 0);
  const visitsOf = (f) => data.visits[f.finding_id] || [];
  // A face has no confidence of its own: only a match to a release does.
  const confidenceOf = (f) => (f.finding_type === "person" ? (f.release_match ? f.release_match.confidence : 0) : f.confidence);
  const seconds = (s) => (s >= 90 ? `${Math.round(s / 60)} minutes` : s < 1 ? "under a second" : plural(Math.round(s), "second"));
  const rowOf = (id) => review.overview.categories.find(c => c.category === id);
  const isSigned = (id) => Boolean(rowOf(id).signoff);
  const labelOf = (id) => CATS.find(c => c.id === id).label;
  const SEVERITY_RANK = { high: 0, warn: 1, info: 2 };
  const isGroup = (f) => Number(f.attributes.grouped) > 1; // many small things in one row: asked about last
  const urgency = (f) => Math.min(1.5, ...f.flags.map(x => SEVERITY_RANK[x.severity]));

  // One fixed order for the whole visit, so "3 of 12" always means the same finding.
  const catRank = new Map(CATS.map((c, i) => [c.id, i]));
  const order = [...findings].sort((a, b) => catRank.get(catOf(a)) - catRank.get(catOf(b))
    || (statusOf(a) === "cleared") - (statusOf(b) === "cleared") || isGroup(a) - isGroup(b)
    || urgency(a) - urgency(b) || screenTime(b) - screenTime(a));
  const inCat = (id) => order.filter(f => catOf(f) === id);

  const firstOpen = order.find(f => statusOf(f) === "open") || order[0];
  const state = { cat: firstOpen ? catOf(firstOpen) : CATS[0].id, selected: null, t: 0, showBoxes: true,
                  asking: null, view: "watch", picked: new Set(), scroll: null, filter: "all", q: "", point: null };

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
          form.append(h("label", { class: "tick", for: id }, control, f.label));
        } else {
          control = f.type === "textarea"
            ? h("textarea", { class: "field", id, value: f.value || "", maxLength: f.maxLength || 2000 })
            : h("input", { type: "text", class: "field", id, value: f.value || "", maxLength: f.maxLength || 80,
                           autocomplete: f.autocomplete || "off" });
          form.append(h("label", { for: id }, f.label), control);
        }
        inputs[f.name] = control;
      }
      const error = h("div", { class: "error", role: "alert" });
      let result = null;
      const cancel = h("button", { type: "button", class: "btn", on: { click: () => dlg.close() } }, "Cancel");
      form.append(error, h("div", { class: "actions" }, h("button", { type: "submit", class: "btn main" }, submit), cancel));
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

  // ---------------------------------------------------------------- the question
  // Every question is one the two answers "It's cleared" and "Needs action" both fit.
  function questionFor(f) {
    const cat = catOf(f), a = f.attributes, name = f.label;
    const many = isGroup(f);
    const short = name.length <= LONG_LABEL;
    const anyone = `Is ${name.replace(/^(?:unidentified|incidental) person/i, "person")} cleared to appear?`;
    switch (cat) {
      case "children":
        return [many || !short ? "Are these children cleared to appear?" : anyone,
          "They may be under 18. Check their age, whether they can be recognised, and whether a parent or guardian has agreed. "
          + "The scan cannot tell anyone's age for certain."];
      case "people":
        if (many) return ["Can any of these people be recognised?", `${name}. Check whether any of them needs a release.`];
        if (f.clearance === "not_required") return [short ? anyone : "Is this person cleared to appear?",
          "They are only incidental, so consent is not normally required. Confirm it if you agree."];
        if (a.named_by) return [`Is ${name} cleared to appear?`, ageUnsure(f)
          ? `${a.named_by} said who this is. Their release does not say they are 18 or over, so check that too.`
          : `${a.named_by} said who this is.`];
        if (f.release_match) return [`Is this ${f.release_match.full_name}?`,
          "The face matches the name on a release form. Check it by eye, then clear it."];
        return [short ? anyone : "Is this person cleared to appear?", "No release form on file matches them."];
      case "logos":
        if (a.brand_kind === "sign") return [short ? `Is \u201c${name}\u201d cleared to show?` : "Is this wording cleared to show?",
          `${short ? "" : `${name}. `}This wording is in more than one camera shot. If it is a business or product name, `
          + "decide whether it is justified or cover it in some shots."];
        return [short ? `Is ${name} cleared to show?` : "Is this logo cleared to show?",
          `${short ? "" : `${name}. `}Blur or cover it before delivery, or clear it and say why it is justified.`];
      case "unidentified":
        return [many ? "Are these logos cleared to show?" : "Is this badge or logo cleared to show?",
          `${name}. Nothing in the scan could name ${many ? "them" : "it"}. If it is not a logo at all, clear it.`];
      case "artwork":
        return [many ? "Are these pictures cleared to show?" : "Is this artwork cleared to show?",
          `${name}. Find out who made ${many ? "them" : "it"} and whether you have permission.`];
      case "places": {
        const place = name.replace(/^Possibly /, "").replace(/ \(\d+%\)$/, ""); // the score has its own bar
        return [short ? `Is this ${place}?` : "Is this place cleared to show?",
          `${short ? "" : `${name}. `}This is a suggestion from the picture, not a fact. Check it against your records and make sure you have permission to show it.`];
      }
      case "audio":
        return [short ? `Is \u201c${name}\u201d licensed?` : "Is this music licensed?", short ? "Check it against your cue sheet and licences." : name];
      default:
        return ["Is this right?", `\u201c${name}\u201d`];
    }
  }

  function renderAsk() {
    const box = $("#resolution");
    box.classList.remove("naming");
    const f = state.selected ? byId.get(state.selected) : null;
    if (!f) { box.replaceChildren(...categorySummary()); return; }
    const cat = catOf(f), all = inCat(cat), at = all.indexOf(f), status = statusOf(f);
    const [question, copy] = questionFor(f);
    const last = review.decisions[f.finding_id];
    const sure = confidenceOf(f);
    const step = (dir, name, label) => h("button", { type: "button", class: "step", "aria-label": label,
      disabled: dir < 0 && at === 0, on: { click: () => walk(dir) } }, icon(name));
    const parts = [
      h("div", { class: "kick" }, h("span", { class: status === "cleared" ? "dim" : "hot" },
        all.length > 1 ? `${KIND[cat].one}, ${at + 1} of ${all.length}` : KIND[cat].one),
      step(-1, "chevron-left", "Previous"), step(1, "chevron-right", "Next")),
      h("h2", { tabIndex: -1 }, question), h("p", { class: "copy" }, copy),
    ];
    if (sure > 0 && !f.attributes.named_by) {
      const bar = h("i");
      bar.style.width = `${Math.round(sure * 100)}%`;
      parts.push(h("div", { class: "sure" }, h("div", {}, bar), h("span", { class: "dim" }, `${Math.round(sure * 100)}% sure`)));
    }
    if (last) {
      parts.push(h("p", { class: "decided" }, h("b", {}, last.decision === "cleared" ? "Cleared" : "Needs action"),
        ` by ${last.reviewer}, ${when(last.decided_at)}.`, last.note ? ` \u201c${last.note}\u201d` : null));
    }
    if (!reviewEnabled) parts.push(h("div", { class: "answers" }, h("p", { class: "dim" }, `${statusText(f)}. This copy is for reading only.`)));
    else if (isSigned(cat)) {
      parts.push(h("div", { class: "answers" }, h("p", { class: "dim" }, `${labelOf(cat)} is signed off.`),
        h("button", { type: "button", class: "btn", on: { click: () => reopen(rowOf(cat)) } }, "Re-open to change it")));
    } else parts.push(...(state.asking ? [reasonForm(f)] : [whoIsThis([f]), answerButtons(f)].filter(Boolean)));
    box.replaceChildren(...parts);
  }

  function answerButtons(f) {
    const answer = (decision, label, main) => h("button", { type: "button", class: `btn${main ? " main" : ""}`,
      on: { click: () => {
        if (decision === "cleared" && !review.clear_needs_note.includes(f.finding_id)) { decide(f, decision, ""); return; }
        state.asking = decision;
        renderAsk();
        $("#resolution .reasons button").focus();
      } } }, label);
    return h("div", { class: "answers" }, answer("cleared", "It\u2019s cleared", true), answer("action_required", "Needs action", false),
      h("div", { class: "aside" }, h("button", { type: "button", class: "quiet", on: { click: () => walk(1) } }, "Skip for now"),
        inCat(catOf(f)).length > 1 ? h("a", { class: "quiet link", href: `#signoff/${catOf(f)}` },
          `See all ${inCat(catOf(f)).length} ${KIND[catOf(f)].many}`) : null));
  }

  function reasonForm(f) {
    const clearing = state.asking === "cleared";
    const kind = KIND[catOf(f)];
    const note = h("textarea", { class: "field", id: "note", maxLength: 2000, "aria-label": "Your reason",
      placeholder: "Or write your own" });
    const error = h("p", { class: "error", role: "alert" });
    const send = (text) => {
      if (!text.trim()) { error.textContent = "Choose a reason or write one. It goes in the report."; return; }
      decide(f, clearing ? "cleared" : "action_required", text.trim(), error);
    };
    return h("div", { class: "answers why-so" }, h("h3", {}, clearing ? "Why is it cleared?" : "What needs doing?"),
      h("div", { class: "reasons" }, (clearing ? kind.clear : kind.act).map(text =>
        h("button", { type: "button", class: "btn", on: { click: () => send(text) } }, text))),
      note, error,
      h("div", { class: "pair" }, h("button", { type: "button", class: "btn main", on: { click: () => send(note.value) } }, "Save"),
        h("button", { type: "button", class: "btn", on: { click: () => { state.asking = null; renderAsk(); } } }, "Back")));
  }

  // ---------------------------------------------------------------- who is this?
  // The software never names a face itself. It offers the production's own list, and the reviewer chooses.
  const canBeNamed = (f) => f.finding_type === "person" && !isGroup(f);
  const NOTICE_KEY = "release-me-notice";

  // Names change what a finding is called, and can join two of them, so the page is loaded afresh.
  function reloadAt(hash, text) {
    try { sessionStorage.setItem(NOTICE_KEY, JSON.stringify({ text, y: scrollY })); } catch { /* private mode */ }
    history.replaceState(null, "", hash);
    location.reload();
  }

  function whoIsThis(people) {
    if (!people.length || !people.every(canBeNamed)) return null;
    const n = people.length, named = n === 1 && people[0].attributes.named_by;
    const error = h("p", { class: "error", role: "alert" });
    const send = async (path, body, hash, text) => {
      const who = await ensureReviewer();
      if (!who) return;
      try { await post(path, { ...body, reviewer: who }); reloadAt(hash, text); } catch (e) { error.textContent = e.message; }
    };
    const here = (id = people[0].finding_id) => (state.view === "signoff" ? `#signoff/${state.cat}` : `#${id}`);
    // The scan can find one person twice. A name stays on the list once used: picking it again joins the two.
    const holder = (id) => findings.find(f => f.attributes.named_by && f.release_match.release_id === id);
    if (named) {
      return h("div", { class: "who" }, h("button", { type: "button", class: "quiet link", on: { click: () =>
        send("unname", { finding_id: people[0].finding_id }, here(), `${people[0].label}: name taken off.`) } }, `This is not ${people[0].label}`), error);
    }
    if (!data.released.length) {
      return state.view === "watch" && urls.episode ? h("p", { class: "who dim" }, "To say who this is, ",
        h("a", { class: "link", href: `${urls.episode}#forms` }, "add the names of people with a signed release"), ".") : null;
    }
    const pick = h("select", { class: "field", "aria-label": n === 1 ? "Who is this?" : `Who are these ${n}?` },
      h("option", { value: "" }, n === 1 ? "Who is this?" : `All ${n} are the same person:`),
      data.released.map(r => h("option", { value: r.id }, [r.name, r.about, r.signed ? "" : "release NOT signed", holder(r.id) ? "already picked" : ""].filter(Boolean).join(", "))));
    const save = h("button", { type: "button", class: "btn main", hidden: true, on: { click: () => {
      const chosen = data.released.find(r => r.id === pick.value);
      if (!chosen) return;
      const same = holder(chosen.id);
      const all = inCat(state.cat), at = all.indexOf(people[0]);
      const next = [...all.slice(at + 1), ...all.slice(0, at)].find(x => statusOf(x) === "open" && !people.includes(x));
      send("names", { finding_ids: people.map(f => f.finding_id), release_id: chosen.id },
        state.view === "watch" && next && !ageUnsure(people[0]) ? `#${next.finding_id}` : here(same && same.finding_id),
        same ? `Joined with the other ${chosen.name}.` : `Named ${chosen.name}.`);
    } } }, "Save the name");
    const box = h("div", { class: "who" }, h("div", { class: "pair" }, pick, save), error);
    pick.addEventListener("change", () => {
      save.hidden = !pick.value;
      error.textContent = "";
      box.parentElement.classList.toggle("naming", Boolean(pick.value)); // one answer at a time: the others step aside
    });
    return box;
  }

  async function decide(f, decision, note, error) {
    const who = await ensureReviewer();
    if (!who) return;
    try {
      review = await post("decisions", { finding_ids: [f.finding_id], decision, note, reviewer: who });
    } catch (e) {
      if (error) error.textContent = e.message; else await tell("Not saved", e.message);
      return;
    }
    toast(`${f.label.length > LONG_LABEL ? KIND[catOf(f)].one : f.label}: ${decision === "cleared" ? "cleared" : "needs action"}.`,
      "Change it", () => select(f.finding_id));
    const all = inCat(catOf(f)), at = all.indexOf(f);
    const next = [...all.slice(at + 1), ...all.slice(0, at)].find(x => statusOf(x) === "open");
    if (next) select(next.finding_id); else showCategory(catOf(f));
  }

  // Shown when nothing in the category is waiting: what is left to do about it, and where to go next.
  function categorySummary() {
    const cat = CATS.find(c => c.id === state.cat), row = rowOf(cat.id), all = inCat(cat.id);
    const open = all.filter(f => statusOf(f) === "open"), act = all.filter(f => statusOf(f) === "act");
    const signed = row.signoff && !row.signoff_stale;
    const go = (label, main, run) => h("button", { type: "button", class: `btn${main ? " main" : ""}`, on: { click: run } }, label);
    const elsewhere = CATS.find(c => c.id !== cat.id && inCat(c.id).some(f => statusOf(f) === "open"))
      || CATS.find(c => c.id !== cat.id && !(rowOf(c.id).signoff && !rowOf(c.id).signoff_stale));
    let title, copy;
    const buttons = [];
    const complete = reviewEnabled && review.overview.complete;
    if (open.length) {
      title = `${plural(open.length, "thing")} still to check.`;
      copy = `You skipped ${open.length === 1 ? "it" : "them"} in ${cat.label}.`;
      buttons.push(go("Go back to it", true, () => select(open[0].finding_id)));
    } else if (act.length) {
      title = `${act.length === 1 ? "One thing needs" : `${act.length} things need`} action.`;
      copy = `Everything in ${cat.label} has been checked. Clear what you marked once it is sorted, then sign off.`;
      buttons.push(go("Show me", true, () => select(act[0].finding_id)));
    } else if (!all.length && cat.not_checked) {
      title = `${cat.label} ${cat.id === "facts" ? "were" : "was"}n\u2019t checked.`;
      copy = `${cat.not_checked} You need to check ${cat.id === "facts" ? "them" : "it"} yourself before signing.`;
    } else {
      title = all.length ? `${cat.label}: all checked.` : `Nothing found in ${cat.label}.`;
      copy = signed ? `Signed off by ${row.signoff.reviewer}, ${when(row.signoff.signed_at)}.`
        : reviewEnabled ? "Sign it off when you are happy with it." : "";
    }
    if (complete) {
      title = "Every category is signed off.";
      copy = "The PDF is now the final report.";
      buttons.push(h("a", { class: "btn main", href: urls.pdf }, "Download the PDF"));
    } else {
      if (reviewEnabled && !signed && !open.length && !act.length) {
        buttons.push(h("a", { class: "btn main", href: `#signoff/${cat.id}` }, `Sign off ${cat.label}`));
      }
      if (elsewhere) buttons.push(go(`Next: ${elsewhere.label}`, !buttons.length, () => openCategory(elsewhere.id)));
    }
    return [h("div", { class: "kick" }, h("span", { class: open.length || act.length ? "hot" : "dim" }, complete ? report.title : cat.label)),
      h("h2", { tabIndex: -1 }, title), h("p", { class: "copy" }, copy), h("div", { class: "answers" }, buttons)];
  }

  // ---------------------------------------------------------------- the evidence
  function safeLink(url) {
    if (url && /^https?:\/\//i.test(url)) {
      return [" ", h("a", { class: "link", href: url, target: "_blank", rel: "noopener noreferrer" }, "Source")];
    }
    return url ? [" ", h("code", {}, url)] : [];
  }

  function renderDetail() {
    const box = $("#detail");
    const f = state.selected ? byId.get(state.selected) : null;
    box.hidden = !f;
    if (!f) { box.replaceChildren(); return; }
    const block = (title, ...kids) => h("div", {}, h("h3", {}, title), ...kids);
    const flagItem = x => h("li", {}, x.message, h("span", { class: "dim" }, rules[x.rule_id]
      ? `${x.rule_id}, ${rules[x.rule_id].title}. ${rules[x.rule_id].source}` : x.rule_id));
    const flags = [...f.flags].sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity]);
    const main = flags.filter(x => x.severity !== "info"), notes = flags.filter(x => x.severity === "info");
    const parts = [];
    if (main.length) parts.push(block("Why it was picked out", h("ul", {}, main.map(flagItem))));

    const seen = visitsOf(f);
    const chip = ([from, to]) => h("button", { type: "button", class: "time num", on: { click: () => seek(from) } },
      Math.floor(to) > Math.floor(from) ? `${tc(from)} \u2013 ${tc(to)}` : tc(from));
    parts.push(block("When it is seen",
      h("p", { class: "dim" }, seen.length ? `${seconds(screenTime(f))} on screen, ${seen.length === 1 ? "once" : `${seen.length} separate times`}.` : "No timecode."),
      h("div", { class: "times" }, seen.slice(0, TIMES_SHOWN).map(chip)),
      seen.length > TIMES_SHOWN ? h("details", {}, h("summary", { class: "quiet" }, `${seen.length - TIMES_SHOWN} more times`),
        h("div", { class: "times" }, seen.slice(TIMES_SHOWN).map(chip))) : null));

    const ev = [...f.evidence, ...(f.release_match && !f.attributes.named_by ? f.release_match.evidence : [])];
    if (ev.length || f.release_match) {
      parts.push(block("What the scan found", formPhoto(f),
        f.attributes.named_by ? h("p", {}, `${f.release_match.full_name}, ${f.release_match.release_id}. Named by ${f.attributes.named_by}, not by the scan.`)
          : f.release_match ? h("p", {}, `Matches the release for ${f.release_match.full_name} (${f.release_match.release_id}), ${Math.round(f.release_match.confidence * 100)}%.`) : null,
        h("ul", {}, ev.map(e => h("li", {}, e.detail, safeLink(e.source_url)))),
        f.alternative_matches.length ? h("p", { class: "dim" }, `It could also be ${f.alternative_matches.map(m =>
          `${m.full_name} (${m.release_id}, ${Math.round(m.confidence * 100)}%)`).join(", ")}.`) : null));
    }
    const merge = reviewEnabled ? mergeControls(f) : null;
    if (merge) parts.push(merge);
    const attrs = Object.entries(f.attributes).filter(([k]) => k !== "thumbnail_frame");
    if (notes.length || attrs.length) {
      parts.push(h("details", { class: "tech" }, h("summary", { class: "quiet" }, "Technical details"),
        notes.length ? h("ul", {}, notes.map(flagItem)) : null,
        h("dl", { class: "kv" }, attrs.map(([k, v]) => [h("dt", {}, k.replaceAll("_", " ")), h("dd", {}, v)]))));
    }
    box.replaceChildren(...parts);
  }

  // Two person findings the reviewer says are one person. The server merges them and records why;
  // the page is then reloaded so every list, count and mark shows the merged view.
  function mergeControls(f) {
    if (f.finding_type !== "person" || isSigned(catOf(f))) return null;
    const error = h("p", { class: "error", role: "alert" });
    const run = async (path, body) => {
      error.textContent = "";
      const who = await ensureReviewer();
      if (!who) return;
      try {
        await post(path, { ...body, reviewer: who });
        location.reload(); // the address already names this person
      } catch (e) { error.textContent = e.message; }
    };
    const others = order.filter(g => g.finding_type === "person" && g !== f && !isSigned(catOf(g)));
    const from = (f.attributes.merged_from || "").split(",").map(x => x.trim()).filter(Boolean);
    if (!others.length && !from.length) return null;
    const box = h("details", { class: "merge" }, h("summary", { class: "quiet" }, "Is this the same person as someone else?"));
    if (others.length) {
      const pick = h("select", { class: "field", "aria-label": "The other person" }, h("option", { value: "" }, "Choose the other person"),
        others.map(g => h("option", { value: g.finding_id }, `${g.label}, ${tc(startOf(g))}`)));
      const why = h("input", { class: "field", type: "text", maxLength: 2000, "aria-label": "Reason", placeholder: "How can you tell?" });
      box.append(pick, why, h("div", { class: "actions" }, h("button", { type: "button", class: "btn", on: { click: () => {
        if (!pick.value) { error.textContent = "Choose the other person first."; return; }
        run("merges", { keep_id: f.finding_id, absorb_id: pick.value, reason: why.value });
      } } }, "Join them")));
    }
    if (from.length) {
      box.open = true;
      box.append(h("p", {}, "Joined from: ", from.map((id, i) => [i ? ", " : "", id, " ",
        h("button", { type: "button", class: "quiet link", on: { click: async () => {
          const reason = await ask({ title: "Separate these people", intro: "They will be two findings again, and both need a fresh decision.",
            fields: [{ name: "reason", label: "Why are they different people?", type: "textarea" }], submit: "Separate",
            validate: (v) => (v.reason ? "" : "Give a reason.") });
          if (reason) run("unmerge", { finding_id: id, reason: reason.reason });
        } } }, "separate")])));
    }
    box.append(error, h("p", { class: "dim" }, "Joining keeps every flag from both and clears both decisions. It can be undone."));
    return box;
  }

  // ---------------------------------------------------------------- the line, tabs and player
  function renderLine() {
    const line = $("#line");
    line.classList.toggle("done", !order.some(f => statusOf(f) === "open"));
    const at = (t) => `${(100 * clamp(t, 0, duration)) / (duration || 1)}%`;
    const mark = (kind, from, to) => {
      const i = h("i", { class: kind });
      i.style.left = at(from);
      if (to > from) i.style.width = `max(3px, ${(100 * (to - from)) / (duration || 1)}%)`;
      return i;
    };
    const f = state.selected ? byId.get(state.selected) : null;
    line.replaceChildren(
      ...order.filter(x => x !== f && x.appearances.length && statusOf(x) !== "open").map(x => mark("ok", startOf(x))),
      ...order.filter(x => x !== f && x.appearances.length && statusOf(x) === "open").map(x => mark("", startOf(x))),
      ...(f ? visitsOf(f).map(([from, to]) => mark("sel", from, to)) : []), h("b", { id: "needle" }));
    renderTime();
  }

  // The same buttons in both views: each opens the sign-off page at that category.
  function renderTabs() {
    document.querySelectorAll(".tabs").forEach(tabs => tabs.replaceChildren(...CATS.map((c) => {
      const open = inCat(c.id).filter(f => statusOf(f) !== "cleared").length;
      const row = rowOf(c.id), signed = row.signoff && !row.signoff_stale;
      return h("a", { href: `#signoff/${c.id}`, "aria-current": state.view !== "data" && state.cat === c.id ? "true" : null },
        c.label, open ? h("sup", {}, open, h("span", { class: "sr" }, " to deal with")) : null,
        signed ? h("span", { class: "tickmark", title: "Signed off" }, icon("check"), h("span", { class: "sr" }, "signed off")) : null);
    }), h("a", { href: `#${DATA_VIEW}`, "aria-current": state.view === "data" ? "true" : null }, "Show data")));
    const now = $("main:not([hidden]) .tabs [aria-current]");
    if (now && state.view !== "watch") now.scrollIntoView({ block: "nearest", inline: "center" });
  }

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
    if (needle) needle.style.left = `${duration ? (100 * t) / duration : 0}%`;
    $("#tc-now").textContent = tc(t);
    $("#line").setAttribute("aria-valuenow", Math.round(t));
    $("#line").setAttribute("aria-valuetext", tc(t));
    if (!video) return;
    const drawn = [];
    for (let i = lowerBound(t - BOX_WINDOW_S); i < allBoxes.length && allBoxes[i].t <= t + BOX_WINDOW_S; i++) {
      const b = allBoxes[i], mine = b.fid === state.selected;
      if (!mine && !state.showBoxes) continue;
      const el = h("div", { class: `bbox${mine ? " sel" : ""}` }, h("span", {}, byId.get(b.fid).label));
      Object.assign(el.style, { left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` });
      drawn.push(el);
    }
    $("#boxes").replaceChildren(...drawn);
  }

  function seek(t) {
    state.t = clamp(t, 0, duration || 0);
    if (video && Number.isFinite(state.t)) video.currentTime = state.t;
    renderTime();
  }

  function wirePlayer() {
    const line = $("#line");
    line.addEventListener("click", (e) => {
      const r = line.getBoundingClientRect(), x = e.clientX - r.left;
      const px = (f) => Math.abs((startOf(f) / (duration || 1)) * r.width - x);
      const near = order.filter(f => f.appearances.length && statusOf(f) !== "cleared").sort((a, b) => px(a) - px(b))[0];
      if (near && px(near) <= MARK_REACH_PX) select(near.finding_id); else seek((x / r.width) * duration);
    });
    line.addEventListener("keydown", (e) => {
      const move = { ArrowLeft: -SEEK_STEP_S, ArrowDown: -SEEK_STEP_S, ArrowRight: SEEK_STEP_S, ArrowUp: SEEK_STEP_S }[e.key];
      if (move) { e.preventDefault(); seek(state.t + move); }
      else if (e.key === "Home" || e.key === "End") { e.preventDefault(); seek(e.key === "Home" ? 0 : duration); }
    });
    if (!video) return;
    const play = $("#play");
    const flip = () => (video.paused ? video.play().catch(() => {}) : video.pause());
    const syncIcon = () => play.replaceChildren(icon(video.paused ? "play" : "pause"));
    play.addEventListener("click", flip);
    video.addEventListener("click", flip);
    let raf = 0;
    const tick = () => { state.t = video.currentTime; renderTime(); if (!video.paused) raf = requestAnimationFrame(tick); };
    video.addEventListener("play", () => { syncIcon(); cancelAnimationFrame(raf); tick(); });
    video.addEventListener("pause", () => { syncIcon(); cancelAnimationFrame(raf); state.t = video.currentTime; renderTime(); });
    video.addEventListener("seeked", () => { state.t = video.currentTime; renderTime(); });
    video.addEventListener("error", () => {
      $("#frame-note").hidden = false;
      $("#frame-note").textContent = "The review copy could not be played in this browser.";
    });
    $("#detections").addEventListener("change", (e) => { state.showBoxes = e.target.checked; renderTime(); });
    syncIcon();
  }

  // ---------------------------------------------------------------- moving about
  function select(id, focus = true) {
    const f = byId.get(id);
    Object.assign(state, { selected: id, cat: catOf(f), asking: null });
    history.replaceState(null, "", `#${id}`); // so a reload, or coming back, lands on the same finding
    if (f.appearances.length) seek(clearestOf(f));
    if (still && frameUrl(f)) { still.src = frameUrl(f); still.alt = `Frame for ${f.label}`; }
    renderAll();
    if (focus) $("#resolution h2").focus({ preventScroll: true });
  }
  function showCategory(id) {
    Object.assign(state, { selected: null, cat: id, asking: null });
    renderAll();
    $("#resolution h2").focus({ preventScroll: true });
  }
  function openCategory(id) {
    const all = inCat(id), next = all.find(f => statusOf(f) === "open");
    if (next || (all.length && (!reviewEnabled || isSigned(id)))) select((next || all[0]).finding_id); else showCategory(id);
  }
  function walk(dir) {
    const all = inCat(state.cat), at = all.findIndex(f => f.finding_id === state.selected) + dir;
    if (all[at]) select(all[at].finding_id); else if (dir > 0) showCategory(state.cat);
  }

  let toastTimer = 0;
  function toast(text, action, run) {
    const box = $("#toast");
    clearTimeout(toastTimer);
    box.replaceChildren(h("span", {}, text), action ? h("button", { type: "button", class: "link", on: { click: () => { box.hidden = true; run(); } } }, action) : "");
    box.hidden = false;
    toastTimer = setTimeout(() => { box.hidden = true; }, TOAST_MS);
  }
  const tell = (title, text) => ask({ title, intro: text, fields: [], submit: "OK" });

  // ---------------------------------------------------------------- the full list
  function renderList() {
    if (!$("#list").open) return;
    const only = state.point === null ? null : new Set(data.key_points[state.point].finding_ids);
    const q = state.q.toLowerCase();
    const pool = order.filter(f => (!only || only.has(f.finding_id))
      && (!q || `${f.label} ${labelOf(catOf(f))} ${JSON.stringify(f.attributes)}`.toLowerCase().includes(q)));
    $("#filters").replaceChildren(...FILTERS.map(([id, label]) => h("button", { type: "button", "aria-pressed": String(state.filter === id),
      on: { click: () => { state.filter = id; renderList(); } } },
    `${label} ${pool.filter(f => id === "all" || statusOf(f) === id).length}`)));
    const point = $("#point");
    point.hidden = !only;
    if (only) point.replaceChildren(data.key_points[state.point].text, " ", h("button", { type: "button", class: "quiet link",
      on: { click: () => { state.point = null; renderList(); } } }, "Show everything"));
    const shown = pool.filter(f => state.filter === "all" || statusOf(f) === state.filter);
    $("#findings").replaceChildren(...(shown.length ? CATS.flatMap((c) => {
      const rows = shown.filter(f => catOf(f) === c.id);
      return rows.length ? [h("h3", {}, c.label), h("ul", {}, rows.map(f => h("li", {}, h("button", { type: "button",
        "aria-pressed": String(state.selected === f.finding_id), on: { click: () => { $("#list").close(); select(f.finding_id); scrollTo({ top: 0 }); } } },
      h("span", {}, f.label, h("span", { class: "dim num" }, f.appearances.length ? tc(startOf(f)) : "No timecode")),
      h("span", { class: statusOf(f) === "cleared" ? "dim" : statusOf(f) === "act" ? "hot" : "" }, statusText(f))))))] : [];
    }) : [h("p", { class: "dim" }, "Nothing matches.")]));
  }
  function openList(point = null) {
    Object.assign(state, { point, filter: "all", q: "" });
    $("#search").value = "";
    $("#list").showModal();
    renderList();
  }

  function renderKeyPoints() {
    $("#keypoints").replaceChildren(...(data.key_points.length ? data.key_points.map((p, i) => h("li", {}, p.finding_ids.length
      ? h("button", { type: "button", on: { click: () => openList(i) } }, p.text) : p.text))
      : [h("li", {}, "The scan found nothing in this programme that needs attention.")]));
  }

  // ---------------------------------------------------------------- sign-off, top bar and audit
  function renderBar() {
    if (!reviewEnabled) return;
    const o = review.overview;
    const signed = o.categories.filter(c => c.signoff && !c.signoff_stale).length;
    $("#review-pill").textContent = `${signed} of ${CATS.length} signed off`;
    const swap = $("#to-signoff"), signing = state.view !== "watch";
    swap.textContent = signing ? "Watch" : o.complete ? "Signed off" : "Sign off";
    swap.setAttribute("href", signing ? `#${state.selected || "watch"}` : `#signoff/${state.cat}`);
    $("#pdf-label").textContent = o.complete ? "Download PDF" : "Draft PDF";
  }

  // ---------------------------------------------------------------- the sign-off page
  // What is still to check is split so that things needing the same answer sit together.
  function openGroups(cat, open) {
    const split = (tests) => {
      const left = new Set(open);
      return tests.map(([title, test]) => {
        const items = [...left].filter(test);
        items.forEach(f => left.delete(f));
        return { title, items };
      });
    };
    const verdict = (v) => (f) => f.attributes.verification === v;
    const rest = () => true;
    if (cat === "people") {
      const [glimpses, ...named] = split([["Seen briefly or unclearly", isGroup], ["Check their age", ageUnsure],
        ["May match a release form", f => f.release_match], ["No release form found", rest]]);
      return [{ ...named[0], oneByOne: true }, ...named.slice(1), glimpses];
    }
    if (cat === "logos") return split([["Shop signs and names", f => f.attributes.brand_kind === "sign"], ["Logos and brands", rest]]).reverse();
    if (cat === "facts") {
      return split([["Sources disagree", verdict("disputed")],
        ["Disagreement from outside your trusted list", f => f.attributes.disputed_outside_list],
        ["Not searched: names a contributor", f => f.attributes.not_searched],
        ["Some support, not enough", verdict("partially_verified")],
        ["Nothing found to support it", rest]]);
    }
    return [{ title: "To check", items: open }];
  }

  const ageUnsure = (f) => catOf(f) === "people" && f.flags.some(x => x.rule_id === "HSE-04");

  function cardFacts(f) {
    const a = f.attributes, seen = visitsOf(f).length;
    const out = [];
    if (a.named_by) out.push(`Named by ${a.named_by}`);
    else if (f.release_match) out.push(`Could be ${f.release_match.full_name}, ${Math.round(f.release_match.confidence * 100)}%`);
    else if (catOf(f) === "places") out.push(`${Math.round(f.confidence * 100)}% sure`);
    if (ageUnsure(f)) out.push("Check their age");
    if (seen) out.push(seen === 1 ? `Once, at ${tc(startOf(f))}` : isGroup(f) ? `${a.grouped} glimpses` : `${seen} times, ${seconds(screenTime(f))}`);
    return out;
  }

  const nameOn = (f) => f.label.replace(/^(?:Unidentified|Incidental) person/, "Person").replace(/^Possibly /, "").replace(/ \(\d+%\)$/, "");
  const canPick = () => reviewEnabled && !isSigned(state.cat);

  function pickBox(f) {
    if (!canPick()) return null;
    const box = h("input", { type: "checkbox", value: f.finding_id, "aria-label": `Pick ${nameOn(f)}` });
    box.checked = state.picked.has(f.finding_id);
    box.addEventListener("change", () => { state.picked[box.checked ? "add" : "delete"](f.finding_id); syncPicks(); });
    return box;
  }
  // Once the video and pictures are deleted there is nothing to watch, and a card is its words alone.
  const watchable = Boolean(urls.proxy || urls.frames);
  const watchLink = (f) => (watchable && f.appearances.length ? h("a", { class: "watch", href: `#${f.finding_id}`,
    "aria-label": `Watch ${nameOn(f)}`, title: "Watch" }, icon("play")) : null);
  const verdictOf = (f) => (review.decisions[f.finding_id]
    ? h("small", { class: statusOf(f) === "act" ? "hot" : "dim" }, `${statusOf(f) === "act" ? "Needs action" : "Cleared"}: ${review.decisions[f.finding_id].note || review.decisions[f.finding_id].initials}`)
    : null);

  // People, logos, artwork and places are judged by eye, so each is a picture.
  function pictureCard(f) {
    const view = data.close_ups[f.finding_id];
    const frame = h("span", { class: "pic" });
    if (view) {
      const img = h("img", { src: urls.frames + view.path, alt: "", loading: "lazy", decoding: "async" });
      const cut = h("span", { class: "cut" }, img); // keeps the picture's own shape, so the outline sits true
      cut.style.aspectRatio = view.ratio;
      cut.style[view.ratio < 4 / 3 ? "height" : "width"] = "100%";
      img.addEventListener("error", () => cut.remove());
      frame.append(cut);
      if (view.mark) {
        const ring = h("i");
        ["left", "top", "width", "height"].forEach((side, n) => { ring.style[side] = `${view.mark[n]}%`; });
        cut.append(ring);
      }
    }
    return h("li", { class: urls.frames ? "card" : "card plain" }, h("label", {}, pickBox(f), urls.frames ? frame : null,
      h("strong", {}, nameOn(f)), h("small", { class: "dim" }, cardFacts(f).map(x => h("span", {}, x))), verdictOf(f)), watchLink(f));
  }

  // A fact can clear on sources that are not on the trusted list, and then it has to say so.
  const NO_TRUST = "No trusted source";
  const noTrust = (f) => f.attributes.no_trusted_source === "yes";

  // Facts and music are judged by reading, so each is a line with what was found under it.
  function textCard(f) {
    const a = f.attributes, isFact = catOf(f) === "facts";
    const about = isFact ? [a.origin === "on_screen" ? "Shown on screen" : "Said", tc(startOf(f)), noTrust(f) && NO_TRUST].filter(Boolean)
      : [a.composer && `Composer: ${a.composer}`, a.label, a.library, a.isrc, tc(startOf(f))].filter(Boolean);
    const lead = isFact ? f.flags.find(x => x.rule_id === "HSE-03") : null;
    return h("li", { class: "say" }, h("label", {}, pickBox(f), h("span", {}, h("strong", {}, isFact ? `\u201c${f.label}\u201d` : f.label),
      h("small", { class: "dim" }, about.map(x => h("span", {}, x))), verdictOf(f))),
    h("div", { class: "found" }, lead ? h("p", {}, lead.message) : null,
      h("ul", {}, f.evidence.map(e => h("li", {}, h("span", { class: e.kind.endsWith("_contradicts") ? "hot" : "dim" },
        e.kind.endsWith("_contradicts") ? "Disagrees: " : e.kind.endsWith("_supports") ? "Agrees: " : ""),
      e.detail, safeLink(e.source_url))))), watchLink(f));
  }

  function wallGroup(title, items, { folded = false, oneByOne = false } = {}) {
    if (!items.length) return null;
    const cat = state.cat, reads = cat === "facts" || cat === "audio";
    const list = h("ul", { class: reads ? "says" : "cards" }, items.map(reads ? textCard : pictureCard));
    // Anyone who may be under 18 is picked one by one: nobody should clear a page of them with a single press.
    const all = canPick() && cat !== "children" && !oneByOne && items.length > 1
      ? h("button", { type: "button", class: "btn", "data-all": items.map(f => f.finding_id).join(" "),
        on: { click: (e) => { e.preventDefault(); pickAll(items); } } }, `Select all ${items.length}`) : null;
    const head = [h("h3", {}, title, " ", h("span", { class: "dim" }, items.length)), all];
    if (!folded) return h("section", { class: "group" }, h("div", { class: "grouphead" }, head), list);
    return h("details", { class: "group" }, h("summary", { class: "grouphead" }, head), list);
  }

  function renderWall() {
    if (state.view !== "signoff") return;
    const cat = CATS.find(c => c.id === state.cat), row = rowOf(cat.id), all = inCat(cat.id);
    const of = (status) => all.filter(f => statusOf(f) === status);
    const open = of("open"), act = of("act"), cleared = of("cleared");
    const signed = row.signoff && !row.signoff_stale;
    state.picked = new Set([...state.picked].filter(id => byId.has(id) && catOf(byId.get(id)) === cat.id && canPick()));
    const were = cat.id === "facts" ? "were" : "was";
    const say = row.signoff_stale ? "This list changed after it was signed. Re-open it to sign again."
      : signed ? `Signed off by ${row.signoff.reviewer}, ${when(row.signoff.signed_at)}.`
        : !all.length ? (cat.not_checked ? `${cat.label} ${were}n\u2019t checked by the scan. ${cat.not_checked} Check ${cat.id === "facts" ? "them" : "it"} yourself before you sign.` : "The scan found nothing here.")
          : [open.length && `${open.length} to check`, act.length && `${act.length} ${act.length === 1 ? "needs" : "need"} action`, cleared.length && `${cleared.length} cleared`].filter(Boolean).join(", ") + ".";
    const next = CATS.find(c => c.id !== cat.id && !(rowOf(c.id).signoff && !rowOf(c.id).signoff_stale));
    const buttons = !reviewEnabled ? [] : row.signoff ? [
      signed && review.overview.complete ? h("a", { class: "btn main", href: urls.pdf }, "Download the PDF")
        : signed && next ? h("a", { class: "btn main", href: `#signoff/${next.id}` }, `Next: ${next.label}`) : null,
      h("button", { type: "button", class: `btn${row.signoff_stale ? " main" : ""}`, on: { click: () => reopen(row) } }, "Re-open"),
    ] : [h("button", { type: "button", class: "btn main", id: "sign", disabled: !row.signable, on: { click: () => signOff(row) } }, `Sign off ${cat.label}`)];
    const y = scrollY;
    $("#wall").replaceChildren(...[
      h("header", { class: "wallhead" }, h("div", {}, h("h2", { tabIndex: -1 }, review.overview.complete ? "Every section is signed off." : cat.label), h("p", { class: "dim" }, say)),
        h("div", { class: "actions" }, buttons)),
      ...openGroups(cat.id, open).map(g => wallGroup(g.title, g.items, g)),
      wallGroup("Needs action", act),
      wallGroup(`Cleared, ${NO_TRUST.toLowerCase()}`, cleared.filter(noTrust), { folded: open.length + act.length > 0 }),
      wallGroup("Cleared", cleared.filter(f => !noTrust(f)), { folded: open.length + act.length > 0 }),
    ].filter(Boolean));
    scrollTo({ top: y, behavior: "instant" });
    syncPicks();
  }

  function pickAll(items) {
    const every = items.every(f => state.picked.has(f.finding_id));
    items.forEach(f => state.picked[every ? "delete" : "add"](f.finding_id));
    syncPicks();
  }

  // Bring the ticks, the "select all" buttons and the tray into line with what is picked, without redrawing pictures.
  function syncPicks() {
    document.querySelectorAll("#wall input[type=checkbox]").forEach((box) => { box.checked = state.picked.has(box.value); });
    document.querySelectorAll("#wall [data-all]").forEach((b) => {
      const ids = b.dataset.all.split(" ");
      b.textContent = ids.every(id => state.picked.has(id)) ? "Select none" : `Select all ${ids.length}`;
    });
    state.asking = null;
    renderTray();
  }

  function renderTray() {
    const tray = $("#tray"), n = state.picked.size, kind = KIND[state.cat];
    tray.classList.remove("naming");
    tray.hidden = !n || state.view !== "signoff";
    if (tray.hidden) { tray.replaceChildren(); return; }
    const button = (text, main, run) => h("button", { type: "button", class: `btn${main ? " main" : ""}`, on: { click: run } }, text);
    const say = h("strong", { role: "status" }, `${n} selected`);
    if (!state.asking) {
      const start = (decision) => () => { state.asking = decision; renderTray(); $("#tray .reasons button").focus(); };
      tray.replaceChildren(say, button("Cleared", true, start("cleared")), button("Needs action", false, start("action_required")),
        h("button", { type: "button", class: "quiet", on: { click: () => { state.picked.clear(); syncPicks(); } } }, "Cancel"),
        whoIsThis([...state.picked].map(id => byId.get(id))) || "");
      return;
    }
    const clearing = state.asking === "cleared";
    const own = h("input", { class: "field", type: "text", maxLength: 2000, "aria-label": "Your reason", placeholder: "Or write your own" });
    const error = h("p", { class: "error", role: "alert" });
    const send = (text) => (text.trim() ? decidePicked(state.asking, text.trim(), error) : (error.textContent = "Choose a reason or write one. It goes in the report."));
    tray.replaceChildren(h("strong", {}, clearing ? `Why ${n === 1 ? "is it" : `are these ${n}`} cleared?` : `What do${n === 1 ? "es it" : ` these ${n}`} need?`),
      h("div", { class: "reasons" }, (clearing ? kind.clear : kind.act).map(text => button(text, false, () => send(text)))),
      h("form", { class: "own", on: { submit: (e) => { e.preventDefault(); send(own.value); } } }, own, h("button", { class: "btn main" }, "Save"),
        button("Back", false, () => { state.asking = null; renderTray(); })), error);
  }

  async function decidePicked(decision, note, error) {
    const who = await ensureReviewer();
    if (!who) return;
    const ids = [...state.picked];
    try {
      review = await post("decisions", { finding_ids: ids, decision, note, reviewer: who });
    } catch (e) { error.textContent = e.message; return; }
    state.picked.clear();
    renderAll();
    $("#wall h2").focus({ preventScroll: true });
    toast(`${ids.length === 1 ? nameOn(byId.get(ids[0])) : `${ids.length} ${KIND[state.cat].many}`}: ${decision === "cleared" ? "cleared" : "needs action"}.`,
      "Change it", () => {
        state.picked = new Set(ids);
        document.querySelectorAll("#wall details").forEach((d) => { if (ids.some(id => d.querySelector(`[value="${id}"]`))) d.open = true; });
        syncPicks();
      });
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
    try { review = await post(path, body); $("#toast").hidden = true; renderAll(); } catch (e) { await tell("Not done", e.message); }
  }

  const onWhat = (target) => (target.split(", ").length > 3 ? `${target.split(", ").length} findings` : target);
  function renderAudit() {
    if (!reviewEnabled) return;
    $("#audit-count").textContent = String(review.audit.length);
    $("#audit-body").replaceChildren(review.audit.length ? h("table", {},
      h("thead", {}, h("tr", {}, ["When", "Who", "Action", "Target", "Detail"].map(x => h("th", {}, x)))),
      h("tbody", {}, [...review.audit].reverse().map(e => h("tr", {}, h("td", {}, when(e.at)),
        h("td", {}, `${e.reviewer} (${e.initials})`), h("td", {}, e.action), h("td", {}, onWhat(e.target)), h("td", {}, e.detail)))))
      : h("p", { class: "dim" }, "Nothing recorded yet."));
  }

  function renderAvatar() {
    const who = savedReviewer();
    const avatar = $("#avatar");
    avatar.hidden = !reviewEnabled;
    avatar.textContent = who ? who.initials.toUpperCase() : "Add initials";
    avatar.setAttribute("aria-label", who ? `Reviewing as ${who.name}. Change` : "Set your initials");
  }

  // ---------------------------------------------------------------- wiring and first render
  function renderAll() {
    renderAsk(); renderDetail(); renderLine(); renderTabs(); renderList(); renderBar(); renderWall(); renderAudit();
  }

  $("#open-list").addEventListener("click", () => openList());
  $("#close-list").addEventListener("click", () => $("#list").close());
  $("#list").addEventListener("click", (e) => { if (e.target === $("#list")) $("#list").close(); }); // the backdrop
  $("#search").addEventListener("input", (e) => { state.q = e.target.value; renderList(); });
  $("#export").addEventListener("click", () => {
    const blob = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
    const a = h("a", { href: URL.createObjectURL(blob), download: `release-me-${report.job_id}.json` });
    a.click(); URL.revokeObjectURL(a.href);
  });
  $("#avatar").addEventListener("click", async () => {
    const v = await ask({ title: "Your initials", intro: "Recorded against every decision and sign-off made in this browser.",
      fields: identityFields(), submit: "Save", validate: identityProblem });
    if (v) saveReviewer(withName(v));
  });
  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input, textarea, select, button, a, summary, dialog, [role=slider]") || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === " " && video) { e.preventDefault(); $("#play").click(); }
    else if (e.key === "ArrowRight" || e.key === "ArrowLeft") walk(e.key === "ArrowRight" ? 1 : -1);
  });

  // The address says what is on screen: #signoff/people is that section of the sign-off page, #P003 is one finding.
  function route() {
    const [page, cat] = location.hash.slice(1).split("/");
    const signing = page === "signoff", view = signing ? "signoff" : page === DATA_VIEW ? "data" : "watch";
    if (state.view === "signoff" && !signing) state.scroll = { cat: state.cat, y: scrollY };
    const back = signing && state.view === "watch" && state.scroll && state.scroll.cat === cat ? state.scroll.y : 0;
    const moved = state.view !== view || state.cat !== cat;
    state.view = view;
    $("#watch").hidden = view !== "watch";
    $("#sections").hidden = !signing;
    $("#showdata").hidden = view !== "data";
    $("#toast").hidden = true;
    if (signing) {
      if (video) video.pause();
      if (CATS.some(c => c.id === cat)) state.cat = cat;
      if (!state.selected || catOf(byId.get(state.selected)) !== state.cat) state.selected = null;
      if (moved) state.picked.clear();
      renderAll();
      if (moved) scrollTo({ top: back, behavior: "instant" });
      return;
    }
    if (view === "data") {
      if (video) video.pause();
      renderAll();
      scrollTo({ top: 0, behavior: "instant" });
      return;
    }
    const start = byId.has(page) ? byId.get(page) : firstOpen;
    if (start && (byId.has(page) || statusOf(start) === "open" || !reviewEnabled)) select(start.finding_id, false); else renderAll();
    scrollTo({ top: 0, behavior: "instant" });
  }

  wirePlayer();
  renderAvatar();
  renderKeyPoints();
  addEventListener("hashchange", route);
  history.scrollRestoration = "manual";
  route();
  try {
    const left = JSON.parse(sessionStorage.getItem(NOTICE_KEY));
    sessionStorage.removeItem(NOTICE_KEY);
    if (left) { scrollTo({ top: left.y, behavior: "instant" }); toast(left.text); }
  } catch { /* private mode */ }
})();
