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
          say(`Reading ${forms.length} form${forms.length === 1 ? "" : "s"}`, 0);
          const data = new FormData();
          forms.forEach(f => data.append("forms", f));
          const reply = await sendForm(formsUrl, data);
          if (!videos.length) next = new URL(reply.url).pathname; // the first form that needs checking
        }
        if (videos.length) {
          say("Uploading 0%", 0);
          await sendVideo(videos[0], episode, (part) => say(part < 1 ? `Uploading ${Math.floor(100 * part)}%` : "Checking the video", part));
        }
        window.onbeforeunload = null;
        location.assign(next);
        if (next === location.pathname) location.reload();
      } catch (e) {
        window.onbeforeunload = null;
        error.textContent = named && episode ? `${e.message} The episode is in the list: open it to try again.` : e.message;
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

  document.querySelectorAll(".addforms input[type=file]").forEach(i => i.addEventListener("change", () => { if (i.files.length) i.form.submit(); }));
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
