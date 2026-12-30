/* Noevra workspace: asking, planning, following a run and the library. */
"use strict";
const { esc, safeUrl, renderMarkdown, inlineMarkdown } = window.NoevraMarkdown;
const { statusMark, laneMark, thumb } = window.NoevraMap;
const $ = (id) => document.getElementById(id);
const icons = (name) => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const state = {
  providers: {},
  provider: "groq",
  model: "",
  connections: {},
  jobs: [],
  jobId: null,
  report: null,
  view: "home",
  stream: null,
  pollTimer: null,
  libraryTimer: null,
  notificationTimer: null,
  misses: 0,
  ticket: 0,
  plan: null,
  deleting: null,
  documents: [],
};
const DEPTHS = {
  quick: "One round of searches and a short report. About 3 to 12 minutes.",
  standard: "A second round for whatever is still open. About 5 to 15 minutes.",
  deep: "Up to three rounds, with more read in full. About 8 to 30 minutes.",
};
const ENGINES = {
  openalex: "OpenAlex",
  pubmed: "PubMed",
  arxiv: "arXiv",
  crossref: "Crossref",
  web: "Open web",
};
const LANE_NOTES = {
  primary: ["Primary evidence", "Original studies and data"],
  independent: ["Independent checks", "Replications and reviews by others"],
  counter: ["Counter-evidence", "Null results, limits and criticism"],
};
const STAGES = [
  ["planning", "Plan"],
  ["researching", "Search"],
  ["verifying", "Check"],
  ["writing", "Write"],
  ["reviewing", "Review"],
];

function formatDate(value) {
  // Stored times are UTC without a zone.
  const date = new Date(/Z|[+-]\d\d:\d\d$/.test(value || "") ? value : `${value}Z`);
  return Number.isNaN(date.valueOf())
    ? ""
    : date.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}
function displayProvider(key) {
  return state.providers[key]?.name || key || "";
}
/* A model's exact version in the words its maker uses: claude-sonnet-5-6 is Claude Sonnet 5.6. */
function shortModel(value) {
  const id = String(value || "").split("/").pop();
  const claude = /^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/.exec(id);
  if (claude)
    return `Claude ${claude[1][0].toUpperCase()}${claude[1].slice(1)} ${claude[2]}${claude[3] ? `.${claude[3]}` : ""}`;
  return id.replace(/^gpt-/, "GPT-") || "Choose model";
}
function questionOf(job) {
  // Older investigations stored the plan inside the question.
  return String(job?.query || "").split("\n\nResearch plan: ")[0];
}
function notify(message, error = false, link = null) {
  clearTimeout(state.notificationTimer);
  const box = $("notification");
  box.textContent = message;
  if (link) {
    const open = document.createElement("a");
    open.href = link.href;
    open.textContent = link.label;
    open.addEventListener("click", () => (box.hidden = true));
    box.append(open);
  }
  // A dialog covers the page, so the message has to join it on the top layer.
  if (box.showPopover) {
    if (box.matches(":popover-open")) box.hidePopover();
    box.hidden = false;
    box.showPopover();
  }
  box.classList.toggle("error", error);
  box.hidden = false;
  state.notificationTimer = setTimeout(() => (box.hidden = true), error || link ? 9000 : 4000);
}
function apiMessage(data) {
  if (Array.isArray(data.detail)) return data.detail.map((e) => e.msg).join(" ");
  return typeof data.detail === "string"
    ? data.detail
    : "The server could not complete this request. Try again.";
}
async function request(url, options) {
  let res;
  try {
    res = await fetch(url, options);
  } catch {
    throw new Error("Noevra's server is not responding. Check that it is still running.");
  }
  if (!res.ok) {
    let data = {};
    try {
      data = await res.json();
    } catch {}
    const message = apiMessage(data);
    if (res.status === 401 && message.startsWith("Unlock this workspace"))
      window.NoevraProviders?.requireUnlock();
    throw Object.assign(new Error(message), { status: res.status });
  }
  return res.json();
}
const post = (url, body) =>
  request(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
function openDialog(id) {
  window.NoevraInteractions?.hidePeek();
  if (!$(id).open) $(id).showModal();
}

/* Navigation. The address names the view, so reload, back and sharing a link all work. */
function go(path) {
  if (location.hash === path || (!location.hash && path === "#/")) route();
  else location.hash = path;
}
function showView(view, title) {
  state.view = view;
  document.body.dataset.view = view;
  window.NoevraControls?.close();
  for (const name of ["home", "plan", "running", "report", "library"])
    $(name + "View").hidden = name !== view;
  document.querySelectorAll("[data-nav]").forEach((link) => {
    const active = link.dataset.nav === (["report", "running", "library"].includes(view) ? "library" : "home");
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  document.title = title ? `${title} | Noevra` : "Noevra";
  window.scrollTo({ top: 0, behavior: "instant" });
}
function route() {
  if (document.body.classList.contains("workspace-locked")) return;
  document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
  const id = location.hash.match(/^#\/r\/([\w-]+)$/)?.[1];
  stopObservation();
  state.jobId = id || null;
  if (id) return openJob(id);
  if (location.hash === "#/library") {
    showView("library", "Library");
    renderLibrary();
    loadJobs();
  } else if (location.hash === "#/plan" && (state.plan ||= savedPlan())) {
    renderPlan();
    showView("plan", "Check the plan");
  } else {
    showView("home");
    renderHomeMap();
  }
}
async function openJob(id) {
  const ticket = ++state.ticket;
  // The question field is not what this address asked for, so it does not flash by first.
  $("homeView").hidden = true;
  try {
    const job = await request(`/api/v1/research/${encodeURIComponent(id)}`);
    if (ticket !== state.ticket) return;
    if (job.status === "done") {
      const report = await request(`/api/v1/research/${encodeURIComponent(id)}/report`);
      if (ticket === state.ticket) displayReport(report);
    } else followRun(id, job);
  } catch (error) {
    if (ticket !== state.ticket) return;
    notify(error.status === 404 ? "This investigation is no longer in the library." : error.message, true);
    if (state.view === "home" || error.status === 404) go("#/library");
  }
}

/* Asking */
function setDepth(value) {
  document.querySelector(`[name="depth"][value="${value}"]`).checked = true;
  $("depthNote").textContent = DEPTHS[value];
}
const depth = () => document.querySelector('[name="depth"]:checked').value;
function read(key) {
  try {
    return JSON.parse(localStorage.getItem("noevra.desk." + key)) || {};
  } catch {
    return {};
  }
}
function write(key, data) {
  try {
    if (Object.keys(data).length) localStorage.setItem("noevra.desk." + key, JSON.stringify(data));
    else localStorage.removeItem("noevra.desk." + key);
  } catch {
    notify("This browser blocks storage, so this was not saved.", true);
  }
}
function saveBrief() {
  const question = $("queryInput").value,
    plan = $("deskPlan").value;
  const documents = state.documents.filter((doc) => doc.id);
  write("brief", question || plan || documents.length ? { question, plan, documents } : {});
}
function setQuestion(question, guidance = "") {
  $("queryInput").value = question;
  $("deskPlan").value = guidance;
  $("guidanceBox").hidden = !guidance;
  showFormError("");
  saveBrief();
}
function showFormError(message, field) {
  $("formError").textContent = message;
  $("formError").hidden = !message;
  $("queryInput").toggleAttribute("aria-invalid", field === "queryInput");
  if (field) $(field).focus();
}
/* The model connection a request travels with. The key stays in this tab's memory. */
function connection() {
  const own = state.connections[state.provider] || {};
  const local = ["ollama", "custom"].includes(state.provider);
  return {
    provider: state.provider,
    model: state.model,
    auth_type: own.auth === "oauth" ? "oauth" : "api_key",
    api_key: own.key || null,
    base_url: local ? own.endpoint || null : null,
  };
}

/* The person's own documents. They are read on this computer and join the report as sources. */
function renderDocuments() {
  $("documentList").hidden = !state.documents.length;
  $("documentList").innerHTML = state.documents
    .map((doc, n) => {
      const size = doc.pages ? plural(doc.pages, "page") : doc.words ? `${doc.words.toLocaleString()} words` : "";
      return `<li${doc.id ? "" : ' aria-busy="true"'}><span>${esc(doc.title)}</span>${size ? `<small>${size}</small>` : ""}${doc.id ? `<button class="icon-button" type="button" data-detach="${n}" aria-label="Remove ${esc(doc.title)}">${icons("close")}</button>` : ""}</li>`;
    })
    .join("");
  saveBrief();
}
async function addDocuments(files) {
  showFormError("");
  const room = 10 - state.documents.length;
  const failed = files.length > room ? ["An investigation takes at most 10 documents."] : [];
  await Promise.all(
    [...files].slice(0, Math.max(0, room)).map(async (file) => {
      const waiting = { title: file.name };
      state.documents.push(waiting);
      renderDocuments();
      try {
        const added = await request("/api/v1/documents", {
          method: "POST",
          headers: { "X-File-Name": encodeURIComponent(file.name), "Content-Type": "application/octet-stream" },
          body: file,
        });
        const known = state.documents.some((doc) => doc.id === added.id);
        if (known) state.documents = state.documents.filter((doc) => doc !== waiting);
        else Object.assign(waiting, added);
      } catch (error) {
        state.documents = state.documents.filter((doc) => doc !== waiting);
        failed.push(`${file.name}: ${error.message}`);
      }
      renderDocuments();
    }),
  );
  if (failed.length) showFormError(failed.join(" "));
}
function detachDocument(n) {
  const [doc] = state.documents.splice(n, 1);
  renderDocuments();
  $("addMenu").firstElementChild.focus();
  // The server keeps it when an investigation in the library still refers to it.
  request(`/api/v1/documents/${doc.id}`, { method: "DELETE" }).catch(() => {});
}
async function restoreDocuments(ids) {
  const found = await Promise.allSettled(ids.map((id) => request(`/api/v1/documents/${encodeURIComponent(id)}`)));
  state.documents = found.filter((row) => row.status === "fulfilled").map((row) => row.value);
  renderDocuments();
  if (found.some((row) => row.status === "rejected"))
    showFormError("A document of this investigation is no longer on this computer. Add it again.");
}
function investigation() {
  window.NoevraProviders?.selectModel();
  const query = $("queryInput").value.trim();
  if (query.length < 3) {
    showFormError("Write a question first.", "queryInput");
    return null;
  }
  if (!state.model) {
    showFormError("Choose a model before starting.");
    const connected = document.querySelector("#modelSelect option[value]:not([value=''])");
    if (connected) openModelSettings();
    else window.NoevraWorkspace.openSettings("connections");
    return null;
  }
  if (state.documents.some((doc) => !doc.id)) {
    showFormError("Your documents are still being read. Try again in a moment.");
    return null;
  }
  if (!$("includeAcademic").checked && !$("includeWeb").checked && !state.documents.length) {
    showFormError("Allow at least one place to look.");
    openModelSettings();
    return null;
  }
  showFormError("");
  return {
    ...connection(),
    query,
    guidance: $("deskPlan").value.trim(),
    depth: depth(),
    domain_focus: $("domainSelect").value,
    citation_style: $("citationSelect").value,
    language: $("languageSelect").value,
    include_academic: $("includeAcademic").checked,
    include_web: $("includeWeb").checked,
    sources_limit: Number($("sourceLimit").value),
    documents: state.documents.map((doc) => doc.id),
  };
}
async function busy(button, doing, work) {
  const label = [...button.childNodes];
  button.disabled = true;
  button.textContent = doing;
  button.setAttribute("aria-busy", "true");
  try {
    return await work();
  } finally {
    button.disabled = false;
    button.replaceChildren(...label);
    button.removeAttribute("aria-busy");
  }
}
async function start(body) {
  const job = await post("/api/v1/research", body);
  state.documents = [];
  renderDocuments();
  setQuestion("");
  state.plan = null;
  keepPlan();
  loadJobs();
  go(`#/r/${job.job_id}`);
}
async function startResearch(event) {
  event.preventDefault();
  const body = investigation();
  if (!body || $("startResearchBtn").disabled) return;
  try {
    await busy($("startResearchBtn"), "Starting", () => start(body));
  } catch (error) {
    showFormError(error.message);
  }
}
function openModelSettings() {
  if (!Object.keys(state.providers).length) {
    notify("Model providers did not load. Refresh the page.", true);
    return;
  }
  window.NoevraProviders?.selectProvider(state.provider);
  openDialog("modelDialog");
}
async function loadProviders() {
  try {
    state.providers = await request("/api/v1/research/providers");
    const entries = Object.keys(state.providers);
    const preferred = window.NoevraWorkspace.preferences.provider;
    const ready = entries.find((key) => state.providers[key].configured_in_backend);
    // A server on this computer is known only once it is asked, so a chosen one is tried again.
    const usable =
      state.providers[preferred]?.configured_in_backend || ["ollama", "custom"].includes(preferred);
    state.provider = usable || !ready ? preferred : ready;
    if (!entries.includes(state.provider)) state.provider = entries[0];
    window.NoevraProviders?.selectProvider(state.provider);
  } catch (error) {
    $("composerModel").textContent = "Not available";
    notify(error.message, true);
  }
}

/* The evidence map on the first page: the latest report, or an explained example. */
const EXAMPLE = (() => {
  const sources = Array.from({ length: 9 }, (_, i) => ({ source_id: `S-${i}`, title: "Example source" }));
  const claim = (status, level, text, ...evidence) => ({
    status,
    certainty: { level },
    claim: text,
    evidence: evidence.map((n) => ({
      source_id: `S-${Math.abs(n)}`,
      stance: n < 0 ? "weakens" : "supports",
    })),
  });
  return {
    sources,
    claims: [
      claim("supported", "high", "Several strong, independent studies agree, so it stands at the top.", 0, 1, 2, 4),
      claim("supported", "moderate", "Two good studies agree, with a doubt or two left.", 3, 5),
      claim("supported", "moderate", "A second finding of the same kind.", 1, 3),
      claim("contested", "low", "Sources disagree. Dashed lines lead to the ones that weaken it.", 4, 6, -5, -7),
      claim("supported", "very low", "One small study, so it stays near the ground.", 8),
      claim("supported", "very low", "Nobody else has checked this yet.", 6),
    ],
  };
})();
async function renderHomeMap() {
  const host = $("homeMap");
  if (!state.jobsLoaded) return;
  const latest = state.jobs.find((job) => job.status === "done" && job.claims?.supported);
  $("starters").hidden = Boolean(latest);
  if (host.dataset.shown === (latest?.job_id || "example")) return;
  host.dataset.shown = latest?.job_id || "example";
  let report = null;
  if (latest)
    try {
      report = await request(`/api/v1/research/${latest.job_id}/report`);
    } catch {}
  host.innerHTML = '<div class="home-map-note"></div><div class="map-host"></div>';
  const [note, map] = host.children;
  if (report) {
    window.NoevraMap.mount(map, report.sources, report.evidence_matrix, {
      onSelect: () => go(`#/r/${report.job_id}`),
      onSource: () => go(`#/r/${report.job_id}`),
    });
    note.innerHTML = `<h2>Your latest report</h2><p>${esc(questionOf(report))}</p>${balance(latest.claims)}<a href="#/r/${esc(report.job_id)}">Open report</a>`;
  } else {
    window.NoevraMap.mount(map, EXAMPLE.sources, EXAMPLE.claims, {
      caption: "Example map. Choose a claim.",
    });
    note.innerHTML =
      "<h2>How to read a report's map</h2><p>Every point is a claim. The higher it stands, the surer it is. The larger it is, the more independent sources hold it up.</p>";
  }
}

/* Reviewing a plan before any source is searched. It outlives a reload, but its key never does. */
function savedPlan() {
  try {
    return JSON.parse(sessionStorage.getItem("noevra.plan"));
  } catch {
    return null;
  }
}
function keepPlan() {
  try {
    if (!state.plan) return sessionStorage.removeItem("noevra.plan");
    const { api_key, ...body } = state.plan.body;
    sessionStorage.setItem("noevra.plan", JSON.stringify({ ...state.plan, body }));
  } catch {}
}
function planFields() {
  const questions = [...$("planQuestions").querySelectorAll("textarea")]
    .map((field) => field.value.trim())
    .filter(Boolean);
  const vectors = [...$("planLanes").querySelectorAll(".plan-search")].map((row) => ({
    lane: row.dataset.lane,
    title: row.dataset.title || row.querySelector("input").value.trim(),
    search_query: row.querySelector("input").value.trim(),
    target_engine: row.querySelector("select").value,
    rationale: row.dataset.rationale,
    sites: row.dataset.sites ? row.dataset.sites.split(" ") : [],
  }));
  return { questions, vectors };
}
function savePlanEdits() {
  if (!state.plan) return;
  const { questions, vectors } = planFields();
  state.plan.contract.must_resolve = questions;
  state.plan.vectors = vectors;
  keepPlan();
}
async function draftPlan() {
  const body = investigation();
  if (!body) return;
  try {
    const plan = await busy($("draftPlanBtn"), "Drafting plan", () =>
      post("/api/v1/research/plan", body),
    );
    state.plan = { body, ...plan };
    keepPlan();
    go("#/plan");
  } catch (error) {
    showFormError(error.message);
  }
}
function questionRow(text = "") {
  return `<li><textarea rows="1" maxlength="500" aria-label="Sub-question">${esc(text)}</textarea><button class="icon-button" type="button" data-remove="li" aria-label="Remove this sub-question">${icons("close")}</button></li>`;
}
function searchRow(search, lane) {
  const options = Object.entries(ENGINES)
    .map(
      ([key, name]) =>
        `<option value="${key}"${key === (search.target_engine || "openalex") ? " selected" : ""}>${name}</option>`,
    )
    .join("");
  return `<div class="plan-search" data-lane="${lane}" data-title="${esc(search.title || "")}" data-rationale="${esc(search.rationale || "")}" data-sites="${esc((search.sites || []).join(" "))}">${search.title ? `<p>${esc(search.title)}</p>` : ""}<input type="text" maxlength="300" value="${esc(search.search_query || "")}" aria-label="Search words" placeholder="Search words, in English" /><div><select aria-label="Where to search">${options}</select><button class="text-button" type="button" data-remove=".plan-search">Remove</button></div></div>`;
}
function renderPlan() {
  const { contract, vectors } = state.plan;
  $("planQuestion").textContent = state.plan.body.query;
  $("planScope").textContent = contract.scope || "";
  $("planError").hidden = true;
  $("planQuestions").innerHTML = contract.must_resolve.map(questionRow).join("");
  $("planLanes").innerHTML = Object.entries(LANE_NOTES)
    .map(
      ([lane, [name, note]]) =>
        `<section data-lane-group="${lane}"><h3>${laneMark(lane)}${name}</h3><p class="lane-note">${note}</p>${vectors
          .filter((v) => v.lane === lane)
          .map((v) => searchRow(v, lane))
          .join("")}<button class="text-button" type="button" data-add-search="${lane}">Add a search</button></section>`,
    )
    .join("");
}
async function startPlan(event) {
  event.preventDefault();
  const fields = planFields(),
    questions = fields.questions,
    vectors = fields.vectors.filter((row) => row.search_query.length >= 3);
  const problem = !questions.length
    ? "Keep at least one sub-question."
    : !vectors.length
      ? "Keep at least one search."
      : vectors.length > 12
        ? "Use 12 searches or fewer."
        : "";
  $("planError").textContent = problem;
  $("planError").hidden = !problem;
  if (problem) return;
  const { body, contract } = state.plan;
  try {
    await busy($("startPlanBtn"), "Starting", () =>
      start({
        ...body,
        api_key: state.connections[body.provider]?.key || null,
        plan: { contract: { ...contract, question: body.query, must_resolve: questions }, vectors },
      }),
    );
  } catch (error) {
    $("planError").textContent = error.message;
    $("planError").hidden = false;
  }
}

/* Following a run. Saved steps are the single source of truth; events only say when to look. */
function stopObservation() {
  state.stream?.close();
  state.stream = null;
  clearTimeout(state.pollTimer);
  clearInterval(state.clock);
}
/* Time since the question was asked, from the server's own record. */
function tick(job) {
  const from = job.resumed_at || job.created_at;
  const began = Date.parse(from ? `${from}Z` : "");
  const seconds = Math.max(0, Math.floor((Date.now() - began) / 1000));
  $("runElapsed").textContent = Number.isNaN(began) || job.status === "failed"
    ? ""
    : `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
function startClock(id) {
  let seconds = 0;
  state.clock = setInterval(() => {
    tick(state.run);
    // Events can be lost by a sleeping laptop or a proxy; the saved record cannot.
    if (++seconds % 10 === 0 && !document.hidden) refreshRun(id);
  }, 1000);
}
function followRun(id, job) {
  state.runDrawn = "";
  state.waiting = state.note = null;
  $("activeQueryTitle").textContent = questionOf(job) || "Investigation";
  $("runningView").dataset.job = id;
  renderRun(job);
  showView("running", questionOf(job));
  stopObservation();
  if (job.status !== "failed") connectStream(id);
  tick(job);
  if (job.status !== "failed") startClock(id);
}
function renderRun(job) {
  state.run = job;
  const logs = job.step_logs || [];
  const failed = job.status === "failed";
  const current = STAGES.findIndex(([key]) => key === job.status);
  const last = { planner: 1, researcher: 2, verifier: 3, writer: 4, reviewer: 5 }[logs.at(-1)?.node] || 0;
  $("researchStages").innerHTML = STAGES.map(([, name], i) => {
    const kind = failed
      ? i < last ? "done" : ""
      : i < current ? "done" : i === current ? "current" : "";
    return `<span class="${kind}"${kind === "current" ? ' aria-current="step"' : ""}><b>${name}</b></span>`;
  }).join("");
  const rounds = logs.filter((log) => log.node === "researcher").length;
  const waiting = !failed && state.waiting?.until > Date.now();
  $("progressLabel").textContent = waiting
    ? state.waiting.text
    : failed
    ? "Stopped before the report was finished."
    : state.note?.after === logs.length && job.status === "writing"
    ? state.note.text
    : `${job.current_step}${job.status === "researching" && rounds ? `, round ${rounds + 1}` : ""}`;
  $("runMap").classList.toggle("working", !failed && !waiting);
  if (state.logDrawn !== `${job.job_id}/${logs.length}`) {
    state.logDrawn = `${job.job_id}/${logs.length}`;
    $("activityLog").innerHTML = logs.map(logEntry).join("");
  }
  $("cancelResearchBtn").hidden = $("runNote").hidden = failed;
  $("runFailure").hidden = !failed;
  if (failed) {
    $("runFailureReason").textContent = job.error || "The investigation stopped.";
    $("resumeNote").hidden = $("resumeBtn").hidden = !job.can_resume;
    $("retryBtn").className = `${job.can_resume ? "secondary" : "primary"}-button`;
  }
  const sources = logs.flatMap((log) => (log.node === "researcher" ? log.sources || [] : []));
  const claims = logs.findLast((log) => log.node === "verifier")?.claims || [];
  const drawn = `${sources.length}/${claims.length}`;
  if (state.runDrawn === drawn) return;
  state.runDrawn = drawn;
  window.NoevraMap.mount($("runMap"), sources, claims, {
    animate: !failed,
    caption: claims.length
      ? "Choose a claim or a source to see what connects them."
      : sources.length
        ? `${plural(sources.length, "source")} found. Claims appear once their passages are checked.`
        : "Sources appear here as they are found.",
  });
}
const LEFT_OUT = {
  off_topic: "Not about the question",
  weaker: "Weaker than a chosen source on the same point",
  repeats: "Repeats a chosen source",
  outdated: "Replaced by newer work",
  no_room: "Worth reading, but the source limit was reached",
  not_weighed: "Ranked too low to be weighed",
  "": "No reason given",
};
function leftOut(log) {
  const rows = [
    ...(log.retracted || []).map((source) => ({ ...source, why: "retracted" })),
    ...(log.left_out || []),
  ];
  const groups = Object.entries({ retracted: "Retracted", ...LEFT_OUT })
    .map(([why, name]) => [name, rows.filter((row) => row.why === why)])
    .filter(([, group]) => group.length);
  if (!groups.length) return "";
  return `<details class="found left-out"><summary>See what was left out</summary>${groups
    .map(([name, group]) => `<h3>${name}</h3><ul>${group.map(({ title, url }) => `<li>${/^https?:/.test(url) ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(title || url)}</a>` : esc(title || "Untitled source")}</li>`).join("")}</ul>`)
    .join("")}</details>`;
}
function logEntry(log) {
  const searches = log.vectors?.length
    ? `<ul>${log.vectors.map((v) => `<li>${laneMark(v.lane)}${esc(v.search_query)} <span>${esc(ENGINES[v.target_engine] || v.target_engine || "")}</span></li>`).join("")}</ul>`
    : "";
  const found = log.node === "researcher" && log.sources?.length
    ? `<details class="found"><summary>See what was found</summary><ul>${log.sources.map((s) => `<li>${laneMark(s.lane)}${esc(s.title || "Untitled source")}</li>`).join("")}</ul></details>`
    : "";
  const changes = log.proofread?.changes || [];
  const changed = changes.length
    ? `<details class="found"><summary>See what was changed</summary><ul class="edits">${changes.map(({ was, now }) => `<li><span><del>${inlineMarkdown(was)}</del>${now ? `<ins>${inlineMarkdown(now)}</ins>` : "<small>Removed</small>"}</span></li>`).join("")}</ul></details>`
    : "";
  return `<li class="leg"><h2>${esc(log.title || log.node)}</h2><p>${esc(log.detail || "")}</p>${searches}${found}${leftOut(log)}${changed}</li>`;
}
async function refreshRun(id) {
  if (state.jobId !== id) return;
  try {
    const job = await request(`/api/v1/research/${encodeURIComponent(id)}`);
    if (state.jobId !== id) return;
    state.misses = 0;
    if (["done", "failed"].includes(job.status)) {
      stopObservation();
      loadJobs();
      if (job.status === "done") return openJob(id);
    }
    renderRun(job);
  } catch (error) {
    if (++state.misses >= 5) {
      stopObservation();
      $("progressLabel").textContent = `${error.message} Reload this page to reconnect.`;
    }
  }
}
function connectStream(id) {
  state.misses = 0;
  const stream = (state.stream = new EventSource(
    `/api/v1/research/${encodeURIComponent(id)}/stream`,
  ));
  for (const type of ["status", "node_complete", "done"])
    stream.addEventListener(type, () => refreshRun(id));
  stream.addEventListener("note", (event) => {
    // A step within a stage; it stands until the next saved step.
    state.note = { text: JSON.parse(event.data).text, after: state.run?.step_logs?.length || 0 };
    if (state.run) renderRun(state.run);
  });
  stream.addEventListener("waiting", (event) => {
    const { seconds, reason } = JSON.parse(event.data);
    state.waiting = {
      until: Date.now() + seconds * 1000,
      text: `${reason} Continuing in ${plural(Math.ceil(seconds), "second")}.`,
    };
    $("progressLabel").textContent = state.waiting.text;
    setTimeout(() => state.view === "running" && refreshRun(id), seconds * 1000 + 50);
  });
  stream.addEventListener("error", (event) => {
    if (event.data) return refreshRun(id);
    // The stream dropped, not the research: fall back to asking for saved progress.
    stream.close();
    const poll = async () => {
      await refreshRun(id);
      if (state.jobId === id && state.view === "running" && state.misses < 5 && !$("cancelResearchBtn").hidden)
        state.pollTimer = setTimeout(poll, 3000);
    };
    if (state.stream === stream) state.pollTimer = setTimeout(poll, 1500);
  });
}
async function cancelRun() {
  const id = state.jobId;
  try {
    await busy($("cancelResearchBtn"), "Cancelling", () =>
      request(`/api/v1/research/${encodeURIComponent(id)}`, { method: "DELETE" }),
    );
    refreshRun(id);
  } catch (error) {
    notify(error.message, true);
  }
}
/* Goes on after the last finished step with the chosen model: the first one may be out of quota. */
async function resumeRun(button) {
  const job = state.run;
  window.NoevraProviders?.selectModel();
  if (!state.model) return openModelSettings();
  try {
    await busy(button, "Continuing", () =>
      post(`/api/v1/research/${encodeURIComponent(job.job_id)}/resume`, connection()),
    );
    await openJob(job.job_id);
    loadJobs();
    $("activeQueryTitle").focus();
  } catch (error) {
    notify(error.message, true);
  }
}
function runAgain(source) {
  const settings = source?.settings || {};
  setQuestion(questionOf(source), settings.guidance || "");
  if (DEPTHS[settings.depth || source?.depth]) setDepth(settings.depth || source.depth);
  for (const [id, key] of Object.entries({
    domainSelect: "domain_focus",
    languageSelect: "language",
    citationSelect: "citation_style",
    sourceLimit: "sources_limit",
  }))
    if (settings[key] != null) $(id).value = String(settings[key]);
  for (const [id, key] of [
    ["includeAcademic", "include_academic"],
    ["includeWeb", "include_web"],
  ])
    if (key in settings) $(id).checked = settings[key];
  window.NoevraControls?.sync();
  restoreDocuments(settings.documents || []);
  go("#/");
  $("queryInput").focus();
}

/* Library */
const isRunning = (job) => !["done", "failed"].includes(job.status);
async function loadJobs() {
  clearTimeout(state.libraryTimer);
  const running = new Set(state.jobs.filter(isRunning).map((job) => job.job_id));
  try {
    state.jobs = await request("/api/v1/research?limit=100");
    state.libraryError = "";
    for (const job of state.jobs)
      if (running.has(job.job_id) && !isRunning(job) && state.jobId !== job.job_id)
        notify(
          job.status === "done"
            ? `Report ready: ${questionOf(job)}`
            : `Stopped: ${questionOf(job)}. ${job.error || ""}`,
          job.status === "failed",
          { label: "Open", href: `#/r/${job.job_id}` },
        );
  } catch (error) {
    state.libraryError = error.message;
  }
  state.jobsLoaded = true;
  const active = state.jobs.filter(isRunning).length;
  document.body.classList.toggle("investigating", active > 0);
  $("libraryCount").innerHTML = active ? `${active}<span> running</span>` : "";
  if (state.view === "library") renderLibrary();
  if (state.view === "home") renderHomeMap();
  if (active) state.libraryTimer = setTimeout(loadJobs, 15000);
}
function balance(claims = {}) {
  const parts = Object.keys(window.NoevraMap.STATUS).filter((status) => claims[status]);
  if (!parts.length) return "";
  return `<span class="balance">${parts
    .map(
      (status) =>
        `<span>${statusMark(status)}${claims[status]}<span class="visually-hidden"> ${window.NoevraMap.STATUS[status].toLowerCase()}</span></span>`,
    )
    .join("")}</span>`;
}
function renderLibrary() {
  if (!state.jobsLoaded) return;
  const words = $("librarySearch").value.trim().toLowerCase();
  const jobs = state.jobs.filter((job) => questionOf(job).toLowerCase().includes(words));
  if (!jobs.length) {
    $("libraryList").innerHTML = state.libraryError
      ? `<div class="empty"><h2>The library did not load</h2><p>${esc(state.libraryError)}</p><button class="secondary-button" type="button" data-action="refresh">Try again</button></div>`
      : words
        ? `<div class="empty"><h2>No question matches “${esc(words)}”</h2><p>Search looks at the wording of your questions.</p></div>`
        : '<div class="empty"><h2>Nothing here yet</h2><p>Every investigation you start is kept here, finished or not.</p><a class="primary-button" href="#/">Ask a question</a></div>';
    return;
  }
  let month = "";
  $("libraryList").innerHTML = jobs
    .map((job) => {
      const date = new Date(`${job.created_at}Z`);
      const name = Number.isNaN(date.valueOf()) ? "" : date.toLocaleDateString(undefined, { month: "long", year: "numeric" });
      const heading = name && name !== month ? `<h2 class="library-month">${esc((month = name))}</h2>` : "";
      const facts = [
        formatDate(job.created_at),
        job.depth ? job.depth[0].toUpperCase() + job.depth.slice(1) : "",
        job.sources_count ? plural(job.sources_count, "source") : "",
      ].filter(Boolean);
      const note = isRunning(job)
        ? '<span class="library-state running">Running</span>'
        : job.status === "failed"
          ? '<span class="library-state failed">Stopped</span>'
          : balance(job.claims);
      const kind = isRunning(job) ? "running" : job.status === "failed" ? "stopped" : "";
      return `${heading}<article class="library-item ${kind}">${thumb(job.map, kind)}<a href="#/r/${esc(job.job_id)}">${esc(questionOf(job))}</a><p>${facts.map((fact) => `<span>${esc(fact)}</span>`).join("")}</p>${note}${isRunning(job) ? "" : `<button class="icon-button" type="button" data-delete="${esc(job.job_id)}" aria-label="Delete ${esc(questionOf(job))}">${icons("trash")}</button>`}</article>`;
    })
    .join("");
  if (state.jobs.length === 100)
    $("libraryList").insertAdjacentHTML("beforeend", '<p class="hint">These are your 100 most recent investigations.</p>');
}
async function deleteJob() {
  const id = state.deleting;
  try {
    await request(`/api/v1/research/${encodeURIComponent(id)}/record`, { method: "DELETE" });
    write("notes." + id, {});
    $("deleteDialog").close();
    notify("Investigation deleted.");
  } catch (error) {
    $("deleteDialog").close();
    notify(error.message, true);
  }
  loadJobs();
}

function bindEvents() {
  addEventListener("hashchange", route);
  document.addEventListener("click", (event) => {
    const hit = (name) => event.target.closest(`[data-${name}]`);
    const action = hit("action")?.dataset.action;
    if (action === "settings") window.NoevraWorkspace.openSettings();
    if (action === "connections") window.NoevraWorkspace.openSettings("connections");
    if (action === "model") openModelSettings();
    if (action === "documents") $("documentInput").click();
    if (action === "guidance") {
      $("guidanceBox").hidden = false;
      $("deskPlan").focus();
    }
    if (action === "no-guidance") {
      $("deskPlan").value = "";
      $("guidanceBox").hidden = true;
      saveBrief();
      $("addMenu").firstElementChild.focus();
    }
    if (action === "refresh") loadJobs();
    if (hit("close")) $(hit("close").dataset.close).close();
    if (hit("retry")) runAgain(state.run);
    if (hit("resume")) resumeRun(hit("resume"));
    if (hit("delete")) {
      state.deleting = hit("delete").dataset.delete;
      $("deleteQuestion").textContent = questionOf(
        state.jobs.find((job) => job.job_id === state.deleting),
      );
      openDialog("deleteDialog");
    }
    if (hit("query")) {
      $("domainSelect").value = hit("query").dataset.domain;
      window.NoevraControls?.sync();
      setQuestion(hit("query").dataset.query, $("deskPlan").value);
      $("queryInput").focus();
    }
    if (hit("detach")) detachDocument(Number(hit("detach").dataset.detach));
    if (hit("remove")) {
      event.target.closest(hit("remove").dataset.remove).remove();
      savePlanEdits();
    }
    if (hit("add-search")) {
      const lane = hit("add-search").dataset.addSearch;
      hit("add-search").insertAdjacentHTML("beforebegin", searchRow({}, lane));
      hit("add-search").previousElementSibling.querySelector("input").focus();
    }
    for (const menu of document.querySelectorAll(".export-menu[open]"))
      if (!menu.contains(event.target) || action) menu.open = false;
  });
  document.addEventListener("keydown", (event) => {
    const command = event.ctrlKey || event.metaKey;
    if (command && event.key === "Enter" && state.view === "home" && !document.querySelector("dialog[open]")) {
      event.preventDefault();
      $("researchForm").requestSubmit();
    }
    if (event.key === "Escape")
      document.querySelectorAll(".export-menu[open]").forEach((menu) => {
        menu.open = false;
        menu.firstElementChild.focus();
      });
  });
  $("researchForm").addEventListener("submit", startResearch);
  $("researchForm").addEventListener("input", () => {
    showFormError("");
    saveBrief();
  });
  $("documentInput").addEventListener("change", () => {
    addDocuments([...$("documentInput").files]);
    $("documentInput").value = "";
  });
  const composer = document.querySelector("#researchForm .composer");
  for (const type of ["dragover", "dragleave", "drop"])
    composer.addEventListener(type, (event) => {
      if (!event.dataTransfer?.types.includes("Files")) return;
      event.preventDefault();
      composer.classList.toggle("receiving", type === "dragover");
      if (type === "drop") addDocuments([...event.dataTransfer.files]);
    });
  $("depthField").addEventListener("change", () => setDepth(depth()));
  $("draftPlanBtn").addEventListener("click", draftPlan);
  $("planForm").addEventListener("submit", startPlan);
  for (const type of ["input", "change"]) $("planForm").addEventListener(type, savePlanEdits);
  $("addQuestionBtn").addEventListener("click", () => {
    $("planQuestions").insertAdjacentHTML("beforeend", questionRow());
    $("planQuestions").lastElementChild.querySelector("textarea").focus();
  });
  $("cancelResearchBtn").addEventListener("click", cancelRun);
  $("confirmDeleteBtn").addEventListener("click", deleteJob);
  $("librarySearch").addEventListener("input", renderLibrary);
  $("themeToggle").addEventListener("click", () =>
    window.NoevraWorkspace.setTheme(
      document.documentElement.dataset.theme === "dark" ? "light" : "dark",
    ),
  );
  $("providerSelect").addEventListener("change", () =>
    window.NoevraProviders.chooseProvider($("providerSelect").value),
  );
  $("modelSelect").addEventListener("change", () => window.NoevraProviders.selectModel(true));
  $("customModel").addEventListener("input", () => window.NoevraProviders.selectModel());
  $("revealKeyBtn").addEventListener("click", () => {
    const reveal = $("apiKeyInput").type === "password";
    $("apiKeyInput").type = reveal ? "text" : "password";
    $("revealKeyBtn").textContent = reveal ? "Hide" : "Show";
    $("revealKeyBtn").setAttribute("aria-label", reveal ? "Hide API key" : "Show API key");
    $("revealKeyBtn").setAttribute("aria-pressed", String(reveal));
  });
  addEventListener("pagehide", stopObservation);
}
async function loadWorkspace() {
  // The address opens at once; models and the library arrive behind it.
  route();
  await Promise.allSettled([loadProviders(), location.hash === "#/library" ? null : loadJobs()]);
}
async function init() {
  window.NoevraWorkspace.init();
  window.NoevraControls.init();
  bindEvents();
  bindReport();
  window.NoevraInteractions.init();
  window.NoevraProviders.init();
  if (!(await window.NoevraProviders.unlock())) return;
  const draft = read("brief");
  state.documents = draft.documents || [];
  renderDocuments();
  setQuestion(draft.question || "", draft.plan || "");
  await loadWorkspace();
  await window.NoevraProviders.handleCallback();
}
document.addEventListener("DOMContentLoaded", init);
