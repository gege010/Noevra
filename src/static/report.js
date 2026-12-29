/* Reading a finished investigation: article, evidence, sources, method and notes. */
"use strict";
const READ_LEVELS = {
  "full text": "Read in full text",
  abstract: "Read as abstract",
  excerpt: "Read as search excerpt",
  metadata: "Only its record was available",
};
const COVERAGE = {
  supported: "Answered",
  contested: "Sources disagree",
  open: "Still open",
};
const wideReport = matchMedia("(min-width: 1080px)");
const sourceUrl = (item) =>
  safeUrl(item?.open_url) ||
  safeUrl(item?.url) ||
  (item?.doi ? safeUrl(`https://doi.org/${item.doi}`) : "");
const sourceIndex = (id) => state.report.sources.findIndex((s) => s.source_id === id);
const claims = () => state.report.evidence_matrix;
const lastLog = (node) => state.report.step_logs.findLast((log) => log.node === node) || {};
const coverage = () => lastLog("verifier").coverage || [];
const statusName = (status) => window.NoevraMap.STATUS[window.NoevraMap.known(status)];
const notesKey = () => "notes." + state.report.job_id;

function sourceMeta(source) {
  const authors = (source.authors || []).filter(Boolean);
  const people = authors.length > 3 ? `${authors.slice(0, 3).join(", ")} and others` : authors.join(", ");
  const day = String(source.published_date || "");
  // A paper is known by its year; a web page may be out of date within weeks.
  const when = source.source_type === "web" && day.length === 10 ? formatDate(`${day}T12:00:00Z`) : day.slice(0, 4);
  return [people, source.journal, when]
    .filter((part) => part && part !== "web")
    .join(". ");
}
function displayReport(report) {
  state.report = report;
  report.sources ||= [];
  report.evidence_matrix ||= [];
  report.step_logs ||= [];
  const question = questionOf(report);
  $("reportTitle").textContent = question;
  renderStats();
  renderWarning();
  renderArticle();
  renderAsked();
  renderOpenQuestions();
  state.evidenceFilter = "all";
  $("sourceSearch").value = "";
  window.NoevraControls?.sync();
  renderEvidence();
  renderSources();
  renderMethod();
  renderNotes();
  showInspector();
  showView("report", question);
  setReportTab("Document");
  window.NoevraWorkspace.setupReportNavigation();
}
function renderStats() {
  const report = state.report;
  const counts = Object.keys(window.NoevraMap.STATUS)
    .map((status) => [status, claims().filter((c) => window.NoevraMap.known(c.status) === status).length])
    .filter(([, count]) => count);
  $("claimStrip").innerHTML = counts
    .map(
      ([status, count]) =>
        `<button class="${status}" type="button" data-claims="${status}">${statusMark(status)}<b>${count}</b> ${statusName(status).toLowerCase()}</button>`,
    )
    .join("");
  $("countEvidence").textContent = claims().length || "";
  $("countSources").textContent = report.sources.length || "";
  $("reportStats").textContent =
    `${counts.length ? "" : "No claims were checked. "}${plural(report.sources.length, "source")} collected at ${report.depth || "standard"} depth, ${formatDate(report.generated_at)}.`;
}
/* What the search itself could not reach, so a gap is not mistaken for an absence. */
function searchGaps() {
  const { sources, step_logs } = state.report;
  const silent = new Set(step_logs.flatMap((log) => Object.keys(log.unanswered || {})));
  const lanes = Object.entries(window.NoevraMap.LANES)
    .filter(([lane]) => sources.some((s) => s.lane) && !sources.some((s) => s.lane === lane))
    .map(([, { label }]) => label.toLowerCase());
  return [
    silent.size && `${[...silent].join(" and ")} did not answer every search, so relevant studies may be missing.`,
    lanes.length && `No source was found for ${lanes.join(" or ")}.`,
  ].filter(Boolean);
}
function renderWarning() {
  const review = lastLog("reviewer").critique || {};
  let text = "";
  if (lastLog("writer").evidence_only)
    text = "The report could not be written, so this page lists the checked evidence instead.";
  else if (!claims().some((c) => c.status === "supported"))
    text = claims().length
      ? "No claim in this report is fully supported. Treat it as a list of leads."
      : "The claims in this report were not checked against its sources. Treat it as a list of leads.";
  else if (review.verdict === "UNAVAILABLE")
    text = "The automated review did not finish. Check the passages before you rely on this.";
  else if (review.verdict && review.verdict !== "ACCEPTED")
    text = "The reviewer still had reservations about the wording when this report was finished.";
  const proof = lastLog("writer").proofread;
  if (!text && proof && !proof.complete)
    text = "Not every sentence could be compared with its sources. Check the passages before you rely on this.";
  const notes = searchGaps().map((gap) => `<p>${esc(gap)}</p>`);
  if (text)
    notes.unshift(
      `<p>${esc(text)}${review.weaknesses?.length ? ' <button class="text-button" type="button" data-open-tab="Process">See what it found</button>' : ""}</p>`,
    );
  $("reportWarning").hidden = !notes.length;
  $("reportWarning").innerHTML = notes.join("");
}
function renderArticle() {
  const { html, toc } = renderMarkdown(state.report.report_markdown);
  const article = $("reportArticle");
  article.innerHTML = html;
  // The question is already the page heading; the report's own title stays in exports.
  if (article.firstElementChild?.tagName === "H1") article.firstElementChild.remove();
  nameCitations(article);
  $("reportToc").innerHTML = toc.length
    ? `<h2>Contents</h2>${toc.map((item) => `<a href="#${item.id}" data-section="${item.id}">${inlineMarkdown(item.text)}</a>`).join("")}<a href="#askReport" data-ask>Ask about this report</a>`
    : "";
  typesetMath(article);
}
function nameCitations(host) {
  host.querySelectorAll("[data-citation]").forEach((button) => {
    const source = state.report.sources[button.dataset.citation - 1];
    if (source) button.setAttribute("aria-label", `Source ${button.dataset.citation}: ${source.title || "untitled"}`);
    else button.replaceWith(`[${button.dataset.citation}]`);
  });
}
function typesetMath(host) {
  if (window.renderMathInElement)
    window.renderMathInElement(host, {
      delimiters: [
        { left: "$$", right: "$$", display: true },
        { left: "\\[", right: "\\]", display: true },
        { left: "\\(", right: "\\)", display: false },
      ],
      throwOnError: false,
    });
}
/* Questions put to a finished report. The exchange is saved with it. */
function renderAsked(waiting = "") {
  const rows = (state.report.asked || []).map(
    (row) =>
      `<article><h3>${esc(row.question)}</h3>${
        row.answer ? `<div class="report-article">${renderMarkdown(row.answer).html}</div>` : ""
      }${
        row.covered
          ? ""
          : `<p class="ask-gap"><span>${row.answer ? "This report's sources settle only part of it." : "This report's sources do not answer this."}</span><button class="text-button" type="button" data-investigate="${esc(row.question)}">Investigate it</button></p>`
      }${row.checked === false ? '<p class="hint">This answer could not be compared with its sources. Check the passages before you rely on it.</p>' : ""}</article>`,
  );
  if (waiting)
    rows.push(`<article><h3>${esc(waiting)}</h3><p class="ask-wait" aria-busy="true">Reading the sources for this question</p></article>`);
  $("askThread").innerHTML = rows.join("");
  nameCitations($("askThread"));
  typesetMath($("askThread"));
}
async function askReport(event) {
  event.preventDefault();
  const report = state.report,
    question = $("askInput").value.trim();
  if ($("askBtn").disabled) return;
  if (question.length < 3) return $("askInput").focus();
  if (!state.model) return openModelSettings();
  $("askInput").value = "";
  renderAsked(question);
  try {
    const { asked } = await busy($("askBtn"), "Asking", () =>
      post(`/api/v1/research/${encodeURIComponent(report.job_id)}/questions`, { ...connection(), question }),
    );
    report.asked = asked;
    if (state.report !== report || state.view !== "report")
      return notify("Your question about a report was answered.", false, { label: "Open", href: `#/r/${report.job_id}` });
    renderAsked();
    const last = $("askThread").lastElementChild;
    if (last.getBoundingClientRect().top < 120 || last.getBoundingClientRect().top > innerHeight - 160)
      last.scrollIntoView({ block: "center", behavior: window.NoevraWorkspace.reducedMotion() ? "instant" : "smooth" });
  } catch (error) {
    notify(error.message, true);
    if (state.report !== report) return;
    renderAsked();
    $("askInput").value ||= question;
  }
}
function goToAsk() {
  setReportTab("Document");
  // Often thousands of pixels away, too far to be worth watching.
  $("askForm").scrollIntoView({ block: "center", behavior: "instant" });
  $("askInput").focus({ preventScroll: true });
}
function renderOpenQuestions() {
  const open = [
    ...coverage()
      .filter((item) => item.status === "open")
      .map((item) => item.question),
    ...claims().map((claim) => claim.open_question),
  ].filter(Boolean);
  const unique = [...new Set(open)].slice(0, 6);
  $("openQuestions").hidden = !unique.length;
  $("openQuestions").innerHTML = `<h2 id="openQuestionsTitle">Still open</h2><ul>${unique
    .map(
      (question) =>
        `<li><span>${esc(question)}</span><button class="text-button" type="button" data-investigate="${esc(question)}">Investigate</button></li>`,
    )
    .join("")}</ul>`;
}

/* One detail view, used beside the article and in the sheet on small screens. */
const STANCE = { supports: "For", weakens: "Against" };
const STATION = `<svg class="station-mark" viewBox="0 0 22 20" aria-hidden="true"><circle cx="11" cy="10" r="6"/></svg>`;
function passage(entry, withSource = true) {
  const index = sourceIndex(entry.source_id);
  const source = state.report.sources[index];
  return `<figure class="passage ${STANCE[entry.stance] ? entry.stance : ""}">${STATION}<blockquote>${esc(entry.passage)}</blockquote>${withSource ? `<figcaption>${STANCE[entry.stance] || "On the topic, but does not settle it"}: ${source ? `<button class="source-link" type="button" data-source-index="${index}">${esc(source.title)} [${index + 1}]</button>` : esc(entry.publisher || entry.source_id)}</figcaption>` : ""}</figure>`;
}
function noteField(id) {
  const note = read(notesKey())[id] || {};
  const name = "note-" + id;
  return `<div class="note-field" data-entry="${id}"><label for="${name}">Your note</label><textarea id="${name}" rows="2" maxlength="5000" placeholder="Kept in this browser">${esc(note.text || "")}</textarea><label class="pin"><input type="checkbox"${note.pin ? " checked" : ""} /><span>Pin to Notes</span></label></div>`;
}
function sourceDetail(index) {
  const source = state.report.sources[index];
  const link = sourceUrl(source);
  const uses = claims()
    .map((claim, n) => ({ claim, n, entries: (claim.evidence || []).filter((e) => e.source_id && e.source_id === source.source_id) }))
    .filter((use) => use.entries.length);
  const text = source.passage || source.abstract || source.snippet || "";
  return `<h2 tabindex="-1"><span class="ref-number">${index + 1}</span> ${esc(source.title || "Untitled source")}</h2><p class="source-meta">${esc(sourceMeta(source))}</p><p class="read-level">${esc(READ_LEVELS[source.read] || "Read as search excerpt")}. ${link ? `<a href="${esc(link)}" target="_blank" rel="noopener noreferrer">Open the source</a>` : ""}</p>${
    uses.length
      ? `<h3>What it was used for</h3>${uses.map(({ claim, n, entries }) => `<div class="use"><button class="claim-link" type="button" data-claim-index="${n}">${statusMark(claim.status)}<span>${esc(claim.claim)}</span></button>${entries.map((e) => passage(e, false)).join("")}</div>`).join("")}`
      : `<p>No checked claim quotes this source.</p>${text ? `<figure class="passage">${STATION}<blockquote>${esc(text.slice(0, 900))}${text.length > 900 ? "…" : ""}</blockquote></figure>` : ""}`
  }${sharedData(source)}${noteField("source-" + index)}`;
}
/* How sure a finding is, and what holds it back. */
const DESIGNS = {
  randomised: "Rests on randomised evidence",
  observational: "Rests on observational evidence",
  experiment: "Rests on controlled experiments",
  opinion: "Rests on opinion or an overview",
};
const standing = (claim) =>
  `<span>${statusName(claim.status)}${claim.certainty?.level ? `, ${esc(claim.certainty.level)} certainty` : ""}</span>`;
function certainty(claim) {
  const judged = claim.certainty || {};
  if (!["supported", "contested"].includes(claim.status) || !claim.independent) return "";
  const design = judged.design === "record" ? "An official record or stated fact" : DESIGNS[judged.design];
  const basis = `${design ? `${design}, from` : "Rests on"} ${plural(claim.independent, "independent source")}.`;
  const reasons = [
    ...(judged.concerns || []).map((c) => `${c.domain[0].toUpperCase()}${c.domain.slice(1)}: ${c.why}`),
    ...(judged.limits || []),
  ];
  return `<div class="certainty"><p>${basis}</p>${reasons.length ? `<ul>${reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}</div>`;
}
const SHARED = {
  retells: "Retells",
  retold: "Is retold by",
  included: "Is cited, and probably pooled, by",
  pools: "Cites, and probably pools,",
  overlap: "Draws on many of the same studies as",
  trial: "Reports the same registered trial as",
  version: "Is another version of",
  cohort: "Follows the same people as",
  sibling: "Reports the same study as",
  likely: "Probably reports the findings of",
  likely_retold: "Is probably reported by",
  likely_sibling: "Probably reports the same study as",
};
function sharedData(source) {
  const rows = (source.shares || [])
    .map((row) => ({ how: SHARED[row.how], index: sourceIndex(row.source_id) }))
    .filter((row) => row.how && state.report.sources[row.index]);
  if (!rows.length) return "";
  return `<h3>Shares its data</h3><ul class="shares">${rows.map(({ how, index }) => `<li>${how} <button class="source-link" type="button" data-source-index="${index}">${esc(state.report.sources[index].title)} [${index + 1}]</button></li>`).join("")}</ul>`;
}
function claimDetail(index) {
  const claim = claims()[index];
  return `<p class="claim-status">${statusMark(claim.status)}${standing(claim)}</p><h2 tabindex="-1">${esc(claim.claim)}</h2>${claimBody(claim)}${noteField("claim-" + index)}`;
}
function claimBody(claim) {
  const rank = (stance) => (["supports", "weakens"].indexOf(stance) + 3) % 3;
  const evidence = [...(claim.evidence || [])].sort(
    (a, b) => rank(a.stance) - rank(b.stance),
  );
  const caveat = claim.methodological_caveats || claim.reason;
  return `${evidence.length ? `<div class="sightings">${evidence.map((e) => passage(e)).join("")}</div>` : "<p class=\"caveat\">No passage in the collected sources could be matched to this claim.</p>"}${certainty(claim)}${caveat ? `<p class="caveat">${esc(caveat)}</p>` : ""}`;
}
function overview() {
  const items = coverage();
  return `<div class="inspector-map"></div>${
    items.length
      ? `<h2>What was asked</h2><ul class="coverage">${items.map((item) => `<li>${statusMark(item.status)}<span>${esc(item.question)}<small>${COVERAGE[item.status] || ""}</small></span></li>`).join("")}</ul>`
      : ""
  }<p class="hint">Select a number in the text to read the passage behind it.</p>`;
}
function showInspector(kind, index) {
  const inline = wideReport.matches && !$("panelDocument").hidden;
  document.querySelectorAll(".citation").forEach((button) =>
    button.classList.toggle("active", kind === "source" && Number(button.dataset.citation) === index + 1),
  );
  if (!kind) {
    $("inspector").innerHTML = `<div class="inspector-hold">${overview()}</div>`;
    window.NoevraMap.mount(
      $("inspector").querySelector(".inspector-map"),
      state.report.sources,
      claims(),
      { onSelect: (n) => showInspector("claim", n), onSource: (n) => showInspector("source", n) },
    );
    return;
  }
  const body = kind === "source" ? sourceDetail(index) : claimDetail(index);
  if (inline) $("inspector").innerHTML = '<div class="inspector-hold"></div>';
  const host = inline ? $("inspector").firstElementChild : $("inspectorSheetBody");
  // A field can exist once only, or its label would point at the wrong copy.
  if (!inline) showInspector();
  host.innerHTML = `${inline ? '<button class="text-button" type="button" data-overview>Back to the map</button>' : ""}<div class="detail">${body}</div>`;
  if (!inline) openDialog("inspectorSheet");
  host.scrollTop = 0;
  host.querySelector("h2").focus({ preventScroll: true });
}

function renderEvidence() {
  const filter = state.evidenceFilter;
  const known = window.NoevraMap.known;
  $("evidenceFilter").innerHTML = [["all", "All claims"], ...Object.entries(window.NoevraMap.STATUS)]
    .map(([status, name]) => [status, name, claims().filter((c) => status === "all" || known(c.status) === status).length])
    .filter(([status, , count]) => count || status === filter)
    .map(([status, name, count]) => `<button type="button" data-show="${status}" aria-pressed="${status === filter}">${status === "all" ? "" : statusMark(status)}${name} <b>${count}</b></button>`)
    .join("");
  const shown = claims()
    .map((claim, index) => ({ claim, index }))
    .filter(({ claim }) => filter === "all" || window.NoevraMap.known(claim.status) === filter);
  const map = $("evidenceMap");
  state.evidenceMap = window.NoevraMap.mount(map, state.report.sources, claims(), {
    questions: coverage().map((item) => item.question),
    onQuestion: (n) => {
      const section = document.querySelector(`#evidenceList [data-question="${n}"]`);
      section?.scrollIntoView({
        block: "start",
        behavior: window.NoevraWorkspace.reducedMotion() ? "instant" : "smooth",
      });
    },
    onSource: (index) => showInspector("source", index),
    onSelect: (index) => {
      if (!document.querySelector(`#evidenceList [data-claim-card="${index}"]`)) {
        state.evidenceFilter = "all";
        renderEvidence();
        state.evidenceMap.select(index);
      }
      focusCard(document.querySelector(`#evidenceList [data-claim-card="${index}"]`));
    },
  });
  if (!shown.length) {
    $("evidenceList").innerHTML =
      `<div class="empty"><h2>${filter === "all" ? "No claims were extracted" : `No ${statusName(filter).toLowerCase()} claims`}</h2><p>${filter === "all" ? "The collected sources held no passage that could be checked. Try a narrower question or a deeper run." : "Choose All claims to see the rest."}</p></div>`;
    return;
  }
  const card = ({ claim, index }) =>
    `<article class="claim-card" data-claim-card="${index}" tabindex="-1"><p class="claim-status">${statusMark(claim.status)}${standing(claim)}</p><h3>${esc(claim.claim)}</h3>${claimBody(claim)}<button class="text-button" type="button" data-claim-index="${index}">Add a note</button></article>`;
  const placed = new Set();
  const groups = coverage().map((item, n) => {
    const rows = shown.filter(({ claim }) => !placed.has(claim.claim_id) && item.claim_ids?.includes(claim.claim_id));
    rows.forEach(({ claim }) => placed.add(claim.claim_id));
    if (!rows.length && filter !== "all") return "";
    return `<section data-question="${n}"><h2>${esc(item.question)}</h2>${rows.map(card).join("") || "<p>No claim reached this sub-question.</p>"}</section>`;
  });
  const rest = shown.filter(({ claim }) => !placed.has(claim.claim_id));
  if (rest.length)
    groups.push(`<section data-question="${coverage().length}">${placed.size ? "<h2>Other claims</h2>" : ""}${rest.map(card).join("")}</section>`);
  $("evidenceList").innerHTML = groups.join("");
}
function focusCard(card) {
  card?.focus({ preventScroll: true });
  card?.scrollIntoView({
    block: "center",
    behavior: window.NoevraWorkspace.reducedMotion() ? "instant" : "smooth",
  });
}
function renderSources() {
  const words = $("sourceSearch").value.trim().toLowerCase();
  const uses = new Map();
  claims().forEach((claim) =>
    new Set(window.NoevraMap.bearing(claim).map((e) => e.source_id)).forEach((id) =>
      uses.set(id, (uses.get(id) || 0) + 1),
    ),
  );
  const rows = state.report.sources
    .map((source, index) => ({ source, index }))
    .filter(({ source }) =>
      [source.title, (source.authors || []).join(" "), source.journal, source.doi]
        .join(" ")
        .toLowerCase()
        .includes(words),
    );
  $("sourcesList").innerHTML = rows.length
    ? `<ol>${rows
        .map(({ source, index }) => {
          const link = sourceUrl(source);
          const used = uses.get(source.source_id);
          const { LANES, laneMark } = window.NoevraMap;
          const facts = [
            source.document_id && "Your document",
            READ_LEVELS[source.read] && READ_LEVELS[source.read],
            LANES[source.lane] && laneMark(source.lane) + LANES[source.lane].label,
            used ? `Used in ${plural(used, "claim")}` : "Not quoted",
          ].filter(Boolean);
          return `<li class="${used ? "used" : ""}"><span class="ref-number">${index + 1}</span><div><button class="source-link" type="button" data-source-index="${index}">${esc(source.title || "Untitled source")}</button><p class="source-meta">${esc(sourceMeta(source))}</p><p class="facts">${facts.map((f) => `<span>${f}</span>`).join("")}</p></div>${link ? `<a class="icon-button" href="${esc(link)}" target="_blank" rel="noopener noreferrer" aria-label="Open ${esc(source.title || "source")}">${icons("external")}</a>` : ""}</li>`;
        })
        .join("")}</ol>`
    : `<div class="empty"><h2>${words ? "No source matches that search" : "No sources were found"}</h2></div>`;
}
function renderMethod() {
  const review = lastLog("reviewer").critique || {};
  const plan = lastLog("planner");
  const list = (title, items) =>
    items?.length ? `<h3>${title}</h3><ul>${items.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>` : "";
  const verdict =
    review.verdict === "ACCEPTED"
      ? "Accepted. The reviewing agent found that the citations match the passages behind them."
      : review.verdict === "UNAVAILABLE" || !review.verdict
        ? "The automated review did not finish for this report."
        : "Finished with reservations. These points were not resolved.";
  const settings = state.report.settings || {};
  const run = [
    ["Model", `${shortModel(state.report.model)}, ${displayProvider(state.report.provider)}`],
    ["Depth", state.report.depth],
    ["Your instructions", settings.guidance],
  ].filter(([, value]) => value);
  $("panelProcess").innerHTML = `<div><section><h2>The review</h2><p>${verdict}</p>${list("What needs care", review.weaknesses)}${list("What holds up", review.strengths)}<p class="hint">The review is done by the same kind of model that wrote the report. It is a second look, not proof.</p></section>
    <section><h2>What the agents did</h2><ol class="run-log">${state.report.step_logs.map(logEntry).join("")}</ol></section></div><div>
    ${plan.contract?.must_resolve ? `<section><h2>What the report had to settle</h2>${plan.contract.scope ? `<p>${esc(plan.contract.scope)}</p>` : ""}<ol>${plan.contract.must_resolve.map((q) => `<li>${esc(q)}</li>`).join("")}</ol></section>` : ""}
    <section><h2>Setup</h2><dl>${run.map(([name, value]) => `<div><dt>${name}</dt><dd>${esc(value)}</dd></div>`).join("")}</dl>${safeUrl(state.report.trace_url) ? `<a href="${esc(safeUrl(state.report.trace_url))}" target="_blank" rel="noopener noreferrer">Open the execution trace</a>` : ""}</section></div>`;
}
function noteEntries() {
  return Object.entries(read(notesKey())).flatMap(([id, note]) => {
    const [kind, index] = id.split("-");
    const item = (kind === "source" ? state.report.sources : claims())[index];
    if (!item) return [];
    const refs =
      kind === "source"
        ? [sourceUrl(item)]
        : (item.evidence || []).map((e) => sourceUrl(state.report.sources[sourceIndex(e.source_id)]) || sourceUrl(e));
    return [{ id, kind, index, title: item.title || item.claim, status: item.status, refs: [...new Set(refs.filter(Boolean))], ...note }];
  });
}
function renderNotes() {
  const entries = noteEntries().sort((a, b) => Boolean(b.pin) - Boolean(a.pin));
  $("countNotes").textContent = entries.length || "";
  $("panelNotes").innerHTML = entries.length
    ? `<div class="notes-head"><p>Kept in this browser only.</p><button class="secondary-button" type="button" id="exportNotes">Export notes</button></div>${entries
        .map(
          (entry) =>
            `<article class="note"><button class="${entry.kind}-link" type="button" data-${entry.kind}-index="${entry.index}">${entry.kind === "claim" ? statusMark(entry.status) : ""}<span>${esc(entry.title)}</span></button>${entry.text ? `<p>${esc(entry.text)}</p>` : ""}</article>`,
        )
        .join("")}`
    : '<div class="empty"><h2>No notes on this report</h2><p>Open a source or a claim to write a note or pin it. It will be collected here.</p></div>';
}
function saveNote(field) {
  const notes = read(notesKey());
  const text = field.querySelector("textarea").value;
  const pin = field.querySelector("input").checked;
  if (text.trim() || pin) notes[field.dataset.entry] = { text, pin };
  else delete notes[field.dataset.entry];
  write(notesKey(), notes);
  renderNotes();
}
function saveFile(blob, name) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}
function exportNotes() {
  const body = noteEntries()
    .map((entry) => [`## ${entry.title}`, entry.text, ...entry.refs].filter(Boolean).join("\n\n"))
    .join("\n\n");
  saveFile(
    new Blob([`# ${questionOf(state.report)}\n\n${body}\n`], { type: "text/markdown" }),
    "noevra-notes.md",
  );
}
async function exportReport(button) {
  const format = button.dataset.export;
  document.querySelector(".export-menu").open = false;
  button.disabled = true;
  try {
    const res = await fetch(`/api/v1/research/${encodeURIComponent(state.report.job_id)}/report/${format}`);
    if (!res.ok) throw new Error(apiMessage(await res.json().catch(() => ({}))));
    const header = res.headers.get("Content-Disposition") || "";
    const encoded = header.match(/filename\*=UTF-8''([^;]+)/)?.[1];
    const extension = { download: "md", bibtex: "bib", pdf: "pdf" }[format];
    saveFile(
      await res.blob(),
      encoded
        ? decodeURIComponent(encoded)
        : header.match(/filename="([^"]+)"/)?.[1] || `noevra-report.${extension}`,
    );
  } catch (error) {
    notify(`Export failed. ${error.message}`, true);
  } finally {
    button.disabled = false;
  }
}
async function copyReport() {
  try {
    await navigator.clipboard.writeText(state.report.report_markdown);
    const button = $("copyReportBtn"),
      label = button.querySelector("span"),
      mark = button.querySelector("use");
    label.textContent = "Copied";
    mark.setAttribute("href", "#i-check");
    clearTimeout(state.copyTimer);
    state.copyTimer = setTimeout(() => {
      label.textContent = "Copy";
      mark.setAttribute("href", "#i-copy");
    }, 2000);
    notify("Report copied as Markdown.");
  } catch {
    notify("This browser blocked copying. Export the Markdown file instead.", true);
  }
}
function setReportTab(name, focus = false) {
  document.querySelectorAll("[data-tab]").forEach((tab) => {
    const active = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    $("panel" + tab.dataset.tab).hidden = !active;
    if (active && focus) tab.focus({ preventScroll: true });
  });
  // The bar stays in reach while reading, so a new view starts at its own top.
  const start = $("reportBody").getBoundingClientRect().top + scrollY - document.querySelector(".report-bar").offsetHeight - 24;
  if (scrollY > start) scrollTo({ top: start, behavior: "instant" });
}
function bindReport() {
  $("reportView").querySelector("[role=tablist]").addEventListener("keydown", (event) => {
    const tabs = [...document.querySelectorAll("[data-tab]")];
    const at = tabs.indexOf(document.activeElement);
    const next = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: tabs.length - 1 }[event.key];
    if (next === undefined || at < 0) return;
    event.preventDefault();
    setReportTab(tabs[(next + tabs.length) % tabs.length].dataset.tab, true);
  });
  $("askForm").addEventListener("submit", askReport);
  $("askInput").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $("askForm").requestSubmit();
    }
  });
  document.addEventListener("click", (event) => {
    const hit = (selector) => event.target.closest(selector);
    if (hit("[data-ask]")) {
      event.preventDefault();
      goToAsk();
    }
    if (hit("[data-claims]")) {
      state.evidenceFilter = hit("[data-claims]").dataset.claims;
      renderEvidence();
      setReportTab("Evidence", true);
    }
    if (hit("[data-tab]")) setReportTab(hit("[data-tab]").dataset.tab);
    if (hit("[data-open-tab]")) setReportTab(hit("[data-open-tab]").dataset.openTab, true);
    if (hit("[data-citation]")) showInspector("source", hit("[data-citation]").dataset.citation - 1);
    if (hit("[data-source-index]")) showInspector("source", Number(hit("[data-source-index]").dataset.sourceIndex));
    if (hit("[data-claim-index]")) showInspector("claim", Number(hit("[data-claim-index]").dataset.claimIndex));
    if (hit("[data-overview]")) showInspector();
    if (hit("[data-export]")) exportReport(hit("[data-export]"));
    if (hit("#exportNotes")) exportNotes();
    if (hit("[data-investigate]")) {
      setQuestion(hit("[data-investigate]").dataset.investigate, `Follow-up to: ${questionOf(state.report)}`);
      go("#/");
      $("queryInput").focus();
    }
  });
  document.addEventListener("input", (event) => {
    const field = event.target.closest("[data-entry]");
    if (field) saveNote(field);
  });
  // Mark a claim on the map while its card is being read.
  $("evidenceList").addEventListener("pointerover", (event) => {
    const card = event.target.closest("[data-claim-card]");
    if (card) state.evidenceMap?.select(Number(card.dataset.claimCard));
  });
  $("evidenceFilter").addEventListener("click", (event) => {
    const show = event.target.closest("[data-show]")?.dataset.show;
    if (!show) return;
    state.evidenceFilter = show;
    renderEvidence();
    $("evidenceFilter").querySelector(`[data-show="${show}"]`).focus();
  });
  $("sourceSearch").addEventListener("input", renderSources);
  $("copyReportBtn").addEventListener("click", copyReport);
  $("runAgainBtn").addEventListener("click", () => runAgain(state.report));
}
