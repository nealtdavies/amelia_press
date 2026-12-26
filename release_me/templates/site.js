/* Projects, episodes and forms: dropping files in, starting a scan, and watching it finish.
   Everything else on these pages is an ordinary form that works without this file. */
(() => {
  "use strict";
  const FORM_TYPES = /\.(pdf|jpe?g|png|csv|json)$/i;
  const FAILED = "That did not work. Please try again.";
  const $ = (id) => document.getElementById(id);

  // Our API answers in JSON; a page answers with a page whose message is marked as an alert.
  function problemIn(text) {
    try {
      const { detail } = JSON.parse(text);
      return typeof detail === "string" ? detail : FAILED;
    } catch {
      const alert = new DOMParser().parseFromString(text, "text/html").querySelector("[role=alert]");
      return (alert && alert.textContent.trim()) || FAILED;
    }
  }

  async function sendForm(url, data) {
    const reply = await fetch(url, { method: "POST", body: data }).catch(() => { throw new Error("The connection was lost. Please try again."); });
    if (!reply.ok) throw new Error(problemIn(await reply.text()));
    return reply;
  }

  // Google's web hosting takes at most 32 MB and 60 seconds a request, so forms go a few at a time.
  const BATCH_BYTES = 25 * 1024 * 1024;
  const BATCH_FILES = 5;

  function batches(files) {
    const all = [];
    let size = 0;
    files.forEach(f => {
      const batch = all[all.length - 1];
      if (!batch || batch.length === BATCH_FILES || size + f.size > BATCH_BYTES) { all.push([f]); size = f.size; }
      else { batch.push(f); size += f.size; }
    });
    return all;
  }

  // Sends the forms and says where to go next: the first one that needs checking, or else back to the list.
  async function sendForms(url, files, onProgress) {
    let next = "";
    let done = 0;
    for (const batch of batches(files)) {
      onProgress(done, files.length);
      const data = new FormData();
      batch.forEach(f => data.append("forms", f));
      const landed = new URL((await sendForm(url, data)).url).pathname;
      if (!next.startsWith("/forms/")) next = landed;
      done += batch.length;
    }
    return next;
  }

  const sentence = (message) => /[.!?]$/.test(message) ? message : `${message}.`;
  const partly = (count, message) => count > 1
    ? `${sentence(message)} Others may already have been added: check the list before adding them again.` : message;
  const goTo = (path) => { location.assign(path); if (path === location.pathname) location.reload(); };

  function sendVideo(video, episodeId, onProgress) {
    return new Promise((resolve, reject) => {
      const data = new FormData();
      data.append("video", video);
      data.append("episode_id", episodeId);
      const send = new XMLHttpRequest(); // fetch cannot report how much has been sent
      send.upload.onprogress = (p) => { if (p.lengthComputable) onProgress(p.loaded / p.total); };
      send.onload = () => (send.status === 201 ? resolve() : reject(new Error(problemIn(send.responseText))));
      send.onerror = () => reject(new Error("The connection was lost. Please try again."));
      send.open("POST", "/api/jobs");
      send.send(data);
    });
  }

  // Straight to Google's storage (direct_upload.py): one request for the whole file, carried on from where it
  // stopped if the connection drops or the same file is chosen again.
  const LOST = "The connection was lost. Choose the same file again to carry on from here.";
  const RETRIES = 6;
  const pause = (seconds) => new Promise(r => setTimeout(r, 1000 * seconds));
  const online = () => navigator.onLine ? Promise.resolve()
    : new Promise(r => window.addEventListener("online", r, { once: true }));

  // Asks our server, trying again while it cannot be reached or is still busy with the file.
  async function ask(url, data) {
    for (let attempt = 0; ; attempt += 1) {
      await online();
      const reply = await fetch(url, { method: "POST", body: data }).catch(() => null);
      if (reply && reply.ok) return reply.json();
      if (reply && reply.status !== 503) throw new Error(problemIn(await reply.text()));
      if (attempt >= RETRIES) throw new Error(reply ? problemIn(await reply.text()) : LOST);
      await pause(2 ** attempt);
    }
  }

  // Sends everything from byte `from` on. True when Google has the whole file.
  function sendPart(url, video, from, onProgress) {
    return new Promise((resolve) => {
      const send = new XMLHttpRequest();
      send.upload.onprogress = (p) => onProgress((from + p.loaded) / video.size);
      send.onload = () => resolve(send.status === 200 || send.status === 201);
      send.onerror = () => resolve(false);
      send.open("PUT", url);
      if (from) send.setRequestHeader("Content-Range", `bytes ${from}-${video.size - 1}/${video.size}`);
      send.send(video.slice(from, video.size, "application/octet-stream"));
    });
  }

  async function sendDirect(video, episodeId, onProgress) {
    const data = new FormData();
    data.append("episode_id", episodeId);
    data.append("filename", video.name);
    data.append("size", video.size);
    data.append("modified", video.lastModified);
    let upload = await ask("/api/uploads", data);
    let failures = 0;
    while (upload.received < video.size) {
      const had = upload.received;
      onProgress(had / video.size);
      if (await sendPart(upload.url, video, had, onProgress)) break;
      await pause(2 ** failures);
      upload = await ask("/api/uploads", data); // how far did it get?
      failures = upload.received > had ? 0 : failures + 1;
      if (failures >= RETRIES) throw new Error(LOST);
    }
    onProgress(1);
    await ask(`/api/uploads/${upload.upload_id}/complete`);
  }

  function askForEpisode(video) {
    const box = $("newepisode");
    $("picked").textContent = video.name;
    box.returnValue = "";
    return new Promise((resolve) => {
      box.addEventListener("close", () => resolve(box.returnValue === "go"
        ? { title: $("new-title").value, day: $("new-tx").value } : null), { once: true });
      box.showModal();
      $("new-title").select();
    });
  }

  function wireDrop(zone) {
    const picker = zone.querySelector("input[type=file]");
    const sending = zone.querySelector(".sending");
    const bar = sending.querySelector(".line");
    const said = sending.querySelector("p");
    const error = zone.querySelector(".error");
    const say = (text, done) => { said.textContent = text; bar.style.setProperty("--done", `${100 * done}%`); };

    async function take(files) {
      error.textContent = "";
      const videos = files.filter(f => !FORM_TYPES.test(f.name));
      const forms = files.filter(f => FORM_TYPES.test(f.name));
      if (!files.length || zone.classList.contains("busy")) return;
      if (videos.length > 1) { error.textContent = "Add one master at a time, so its forms go to the right episode."; return; }
      let episode = zone.dataset.episode;
      let formsUrl = zone.dataset.forms;
      const named = !episode && videos.length ? await askForEpisode(videos[0]) : null;
      if (!episode && videos.length && !named) return;
      zone.classList.add("busy");
      sending.hidden = false;
      window.onbeforeunload = () => true;
      let formsSent = false;
      try {
        if (named) {
          const data = new FormData();
          data.append("title", named.title);
          data.append("transmission_date", named.day);
          episode = new URL((await sendForm(`/projects/${zone.dataset.project}/episodes`, data)).url).pathname.split("/").pop();
          formsUrl = `/episodes/${episode}/forms`;
        }
        let next = episode ? `/episodes/${episode}` : location.pathname;
        if (forms.length) {
          const landed = await sendForms(formsUrl, forms, (done, all) =>
            say(all === 1 ? "Reading 1 form" : `Reading ${all} forms, ${done} done`, done / all));
          if (!videos.length) next = landed;
        }
        formsSent = true;
        if (videos.length) {
          say("Uploading 0%", 0);
          const transfer = "direct" in zone.dataset ? sendDirect : sendVideo;
          await transfer(videos[0], episode, (part) => say(part < 1 ? `Uploading ${Math.floor(100 * part)}%` : "Checking the video", part));
        }
        window.onbeforeunload = null;
        goTo(next);
      } catch (e) {
        window.onbeforeunload = null;
        const why = formsSent ? e.message : partly(forms.length, e.message);
        error.textContent = named && episode ? `${sentence(why)} The episode is in the list: open it to try again.` : why;
        zone.classList.remove("busy");
        sending.hidden = true;
        picker.value = "";
      }
    }
    picker.addEventListener("change", () => take([...picker.files]));
    ["dragenter", "dragover"].forEach(n => zone.addEventListener(n, (e) => { e.preventDefault(); zone.classList.add("over"); }));
    ["dragleave", "drop"].forEach(n => zone.addEventListener(n, (e) => { e.preventDefault(); if (n === "drop" || !zone.contains(e.relatedTarget)) zone.classList.remove("over"); }));
    zone.addEventListener("drop", (e) => take([...e.dataTransfer.files]));
  }
  document.querySelectorAll("[data-drop]").forEach(wireDrop);
  // A file dropped beside the zone would otherwise replace the page.
  ["dragover", "drop"].forEach(n => window.addEventListener(n, (e) => { if (!e.target.closest || !e.target.closest("[data-drop]")) e.preventDefault(); }));

  document.querySelectorAll(".addforms").forEach(form => {
    const picker = form.querySelector("input[type=file]");
    const button = form.querySelector("label");
    const error = form.querySelector(".error");
    const label = button.textContent;
    picker.addEventListener("change", async () => {
      const files = [...picker.files];
      if (!files.length) return;
      error.textContent = "";
      picker.disabled = true;
      window.onbeforeunload = () => true;
      try {
        const next = await sendForms(form.getAttribute("action"), files, (done, all) => {
          button.textContent = all === 1 ? "Reading 1 form" : `Reading ${all} forms, ${done} done`;
        });
        window.onbeforeunload = null;
        goTo(next);
      } catch (e) {
        window.onbeforeunload = null;
        error.textContent = partly(files.length, e.message);
        button.textContent = label;
        picker.disabled = false;
        picker.value = "";
      }
    });
  });
  document.querySelectorAll("form[data-confirm]").forEach(f => f.addEventListener("submit", (e) => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
  document.querySelectorAll("[data-copy]").forEach(b => b.addEventListener("click", async () => {
    const from = $(b.dataset.copy);
    from.select();
    try { await navigator.clipboard.writeText(from.value); b.textContent = "Copied"; } catch { b.textContent = "Press copy on your keyboard"; }
  }));

  const facts = $("fact_check");
  const price = $("price");
  // A page reloaded or returned to can keep the tick, so the price always follows the box.
  const showPrice = () => { if (price.dataset.with) price.textContent = facts.checked ? price.dataset.with : price.dataset.without; };
  if (facts) {
    facts.addEventListener("change", showPrice);
    window.addEventListener("pageshow", showPrice);
  }

  const start = $("start");
  if (start) start.addEventListener("click", async () => {
    start.disabled = true;
    try {
      const data = new FormData();
      data.append("fact_check", String(Boolean(facts && facts.checked)));
      const { checkout_url } = await (await sendForm(`/api/jobs/${start.dataset.job}/checkout`, data)).json();
      if (checkout_url) location.href = checkout_url; else location.reload();
    } catch (e) { $("start-error").textContent = e.message; start.disabled = false; }
  });

  const type = $("release_type");
  if (type) {
    const show = () => { $("person").hidden = type.value !== "contributor"; };
    type.addEventListener("change", show);
    show();
  }

  const busy = document.querySelector("[data-busy]");
  if (busy) setInterval(async () => {
    const reply = await fetch(`/api/jobs/${busy.dataset.busy}`).catch(() => null);
    if (reply && reply.ok && !["queued", "processing"].includes((await reply.json()).status)) location.reload();
  }, 5000);
})();
