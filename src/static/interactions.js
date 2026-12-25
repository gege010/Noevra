/* Small interactions shared by every page: sliding selection, passages at hand, quick search. */
(function (root) {
  /* The selected segment is one surface that moves, so the eye can follow the change. */
  const GROUPS = ".depth, .report-tabs, .segments:not([data-for='appearanceTheme'])";
  const CHOSEN = "input:checked + span, [aria-selected='true'], [aria-checked='true']";
  function slide(group) {
    const chosen = group.querySelector(CHOSEN);
    if (!chosen?.offsetWidth) return;
    const outer = group.getBoundingClientRect(),
      inner = chosen.getBoundingClientRect();
    // Dialogs open with a scale, so measure in the group's own pixels.
    const scale = outer.width / group.offsetWidth || 1;
    group.style.setProperty("--thumb-x", `${(inner.left - outer.left) / scale}px`);
    group.style.setProperty("--thumb-w", `${inner.width / scale}px`);
    if (!group.classList.contains("slides"))
      requestAnimationFrame(() => group.classList.add("slides"));
  }
  function initSlides() {
    const sizes = new ResizeObserver((entries) => entries.forEach(({ target }) => slide(target)));
    document.querySelectorAll(GROUPS).forEach((group) => {
      sizes.observe(group);
      new MutationObserver(() => slide(group)).observe(group, {
        subtree: true,
        childList: true,
        characterData: true,
        attributeFilter: ["aria-selected", "aria-checked"],
      });
      group.addEventListener("change", () => slide(group));
    });
    root.NoevraInteractions.slides = () => document.querySelectorAll(GROUPS).forEach(slide);
    document.fonts?.ready.then(root.NoevraInteractions.slides);
  }

  /* Pointing at a citation shows the passage behind it without leaving the sentence. */
  const words = (text) => new Set(String(text).toLowerCase().match(/[\p{L}\p{N}]{4,}/gu) || []);
  function bestUse(source, sentence) {
    const near = words(sentence);
    let best = null,
      top = -1;
    for (const claim of claims())
      for (const entry of claim.evidence || []) {
        if (!entry.source_id || entry.source_id !== source.source_id) continue;
        const overlap = [...words(claim.claim + " " + entry.passage)].filter((w) => near.has(w));
        const score = overlap.length + (entry.stance === "neutral" ? 0 : 0.5);
        if (score > top) [best, top] = [{ claim, entry }, score];
      }
    return best;
  }
  let peekTimer = 0;
  function hidePeek() {
    clearTimeout(peekTimer);
    $("peek").classList.remove("shown");
  }
  function showPeek(button) {
    const source = state.report?.sources[button.dataset.citation - 1];
    if (!source || !button.isConnected) return;
    const use = bestUse(source, button.closest("p, li, td")?.textContent || "");
    const text = use?.entry.passage || source.passage || source.abstract || source.snippet || "";
    const peek = $("peek");
    peek.innerHTML = `<p class="peek-title"><span class="ref-number">${button.dataset.citation}</span>${esc(source.title || "Untitled source")}</p><p class="source-meta">${esc(sourceMeta(source))}</p>${text ? `<blockquote>${esc(text.slice(0, 320))}${text.length > 320 ? "…" : ""}</blockquote>` : ""}<p class="peek-foot">${use ? statusMark(use.claim.status) + `<span>${statusName(use.claim.status)} claim</span>` : "<span>No checked claim quotes this source</span>"}</p>`;
    const at = button.getBoundingClientRect(),
      width = Math.min(380, innerWidth - 24);
    peek.style.width = width + "px";
    peek.style.left = Math.max(12, Math.min(at.left + at.width / 2 - width / 2, innerWidth - width - 12)) + "px";
    const above = at.top - peek.offsetHeight - 10;
    peek.style.top = (above > 130 ? above : at.bottom + 10) + "px";
    peek.dataset.side = above > 130 ? "above" : "below";
    peek.classList.add("shown");
  }
  function initPeek() {
    // The report and the answers to later questions share a column.
    const article = document.querySelector(".document-main");
    article.addEventListener("pointerover", (event) => {
      const button = event.target.closest(".citation");
      if (!button || event.pointerType !== "mouse") return;
      clearTimeout(peekTimer);
      peekTimer = setTimeout(() => showPeek(button), 140);
    });
    article.addEventListener("pointerout", (event) => event.target.closest(".citation") && hidePeek());
    article.addEventListener("focusin", (event) => event.target.matches(".citation:focus-visible") && showPeek(event.target));
    article.addEventListener("focusout", hidePeek);
    article.addEventListener("click", hidePeek);
    addEventListener("scroll", hidePeek, { passive: true });
    addEventListener("hashchange", hidePeek);
  }

  /* Quick search: every report and action from the keyboard. */
  let rows = [],
    at = 0;
  function commands() {
    const list = [
      { name: "Ask a new question", icon: "plus", run: () => { go("#/"); $("queryInput").focus(); } },
      { name: "Open the library", icon: "book", run: () => go("#/library") },
    ];
    if (state.view === "report")
      list.push(
        ...[["Document", "Report"], ["Evidence", "Evidence"], ["Sources", "Sources"], ["Process", "Method"], ["Notes", "Notes"]].map(
          ([tab, name]) => ({ name: `Show ${name.toLowerCase()}`, note: "This report", icon: "file", run: () => setReportTab(tab, true) }),
        ),
        { name: "Ask about this report", note: "This report", icon: "search", run: goToAsk },
        { name: "Copy as Markdown", note: "This report", icon: "copy", run: copyReport },
        { name: "Export as PDF", note: "This report", icon: "download", run: () => exportReport(document.querySelector("[data-export=pdf]")) },
      );
    const dark = document.documentElement.dataset.theme === "dark";
    list.push(
      { name: `Use the ${dark ? "light" : "dark"} theme`, icon: dark ? "sun" : "moon", run: () => root.NoevraWorkspace.setTheme(dark ? "light" : "dark") },
      { name: "Choose a model", icon: "sliders", run: openModelSettings },
      { name: "Settings", icon: "sliders", run: () => root.NoevraWorkspace.openSettings("appearance") },
      { name: "Connections", icon: "sliders", run: () => root.NoevraWorkspace.openSettings("connections") },
    );
    return list;
  }
  function drawPalette() {
    const typed = $("paletteInput").value.trim(),
      wanted = typed.toLowerCase().split(/\s+/).filter(Boolean);
    const fits = (text) => wanted.every((word) => text.toLowerCase().includes(word));
    const reports = state.jobs
      .filter((job) => fits(questionOf(job)))
      .slice(0, typed ? 8 : 4)
      .map((job) => ({
        name: questionOf(job),
        note: isRunning(job) ? "Running" : job.status === "failed" ? "Stopped" : formatDate(job.created_at),
        mark: thumb(job.map, isRunning(job) ? "running" : job.status === "failed" ? "stopped" : ""),
        run: () => go(`#/r/${job.job_id}`),
      }));
    const actions = commands().filter((item) => fits(`${item.name} ${item.note || ""}`));
    const ask = typed.length > 2
      ? [{ name: `Ask “${typed}”`, icon: "arrow", run: () => { setQuestion(typed); go("#/"); $("queryInput").focus(); } }]
      : [];
    const groups = [["Reports", reports], ["Actions", [...actions, ...ask]]].filter(([, items]) => items.length);
    rows = groups.flatMap(([, items]) => items);
    at = 0;
    let n = 0;
    $("paletteList").innerHTML = groups
      .map(
        ([title, items]) =>
          `<div role="group" aria-label="${title}"><p aria-hidden="true">${title}</p>${items
            .map((item) => `<div role="option" id="palette-${n}" data-row="${n++}">${item.mark || icons(item.icon)}<span>${esc(item.name)}</span>${item.note ? `<small>${esc(item.note)}</small>` : ""}</div>`)
            .join("")}</div>`,
      )
      .join("");
    markRow();
  }
  function markRow(scroll = false) {
    $("paletteList").querySelectorAll("[role=option]").forEach((row, n) => {
      row.setAttribute("aria-selected", String(n === at));
      if (n === at && scroll) row.scrollIntoView({ block: "nearest" });
    });
    $("paletteInput").setAttribute("aria-activedescendant", rows.length ? `palette-${at}` : "");
  }
  function runRow() {
    const item = rows[at];
    if (!item) return;
    $("palette").close();
    item.run();
  }
  function openPalette() {
    if (document.body.classList.contains("workspace-locked")) return;
    document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
    $("paletteInput").value = "";
    drawPalette();
    openDialog("palette");
    $("paletteInput").focus();
  }
  function initPalette() {
    $("paletteBtn").addEventListener("click", openPalette);
    $("paletteInput").addEventListener("input", drawPalette);
    $("paletteInput").addEventListener("keydown", (event) => {
      const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
      if (step && rows.length) {
        event.preventDefault();
        at = (at + step + rows.length) % rows.length;
        markRow(true);
      } else if (event.key === "Enter" && !event.isComposing) {
        event.preventDefault();
        runRow();
      }
    });
    $("paletteList").addEventListener("pointermove", (event) => {
      const row = event.target.closest("[data-row]");
      if (!row || at === Number(row.dataset.row)) return;
      at = Number(row.dataset.row);
      markRow();
    });
    $("paletteList").addEventListener("click", (event) => {
      const row = event.target.closest("[data-row]");
      if (!row) return;
      at = Number(row.dataset.row);
      runRow();
    });
    document.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k") {
        event.preventDefault();
        if ($("palette").open) $("palette").close();
        else openPalette();
      } else if (event.key === "Escape") hidePeek();
      else if (
        event.key === "/" &&
        !event.ctrlKey && !event.metaKey && !event.altKey &&
        !event.target.closest("input, textarea, select, [contenteditable]") &&
        !document.querySelector("dialog[open]")
      ) {
        const field = { home: "queryInput", library: "librarySearch" }[state.view];
        event.preventDefault();
        if (field) $(field).focus();
        else openPalette();
      }
    });
  }

  /* A click on the dimmed page closes a dialog, except the lock. */
  function initDialogs() {
    document.querySelectorAll("dialog:not(#unlockDialog)").forEach((dialog) => {
      let began = false;
      const outside = (event) => {
        const box = dialog.getBoundingClientRect();
        return (
          event.target === dialog &&
          (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom)
        );
      };
      dialog.addEventListener("pointerdown", (event) => (began = outside(event)));
      dialog.addEventListener("click", (event) => {
        if (began && outside(event)) dialog.close();
        began = false;
      });
    });
  }
  root.NoevraInteractions = {
    slides() {},
    hidePeek,
    init() {
      initSlides();
      initPeek();
      initPalette();
      initDialogs();
    },
  };
})(window);
