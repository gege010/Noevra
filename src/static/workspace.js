/* Durable non-secret preferences, the settings dialog and report wayfinding. */
(function (root) {
  const allowed = {
    theme: ["system", "light", "dark"],
    reading: ["standard", "large", "extra"],
    depth: ["quick", "standard", "deep"],
    language: ["en", "id"],
    citation: ["ieee", "apa", "nature", "harvard"],
    sources: ["0", "10", "20", "30", "50"],
  };
  const preferences = {
    theme: "system",
    reading: "standard",
    motion: false,
    provider: "groq",
    depth: "standard",
    language: "en",
    citation: "ieee",
    sources: "0",
    revised: 1,
  };
  const fields = {
    appearanceTheme: "theme",
    readingSize: "reading",
    defaultDepth: "depth",
    defaultLanguage: "language",
    defaultCitation: "citation",
    defaultSources: "sources",
  };
  let headings = [],
    frame = 0;
  function save() {
    try {
      localStorage.setItem("scholar_preferences", JSON.stringify(preferences));
    } catch {
      notify("This browser blocks storage. Preferences last until you reload.");
    }
  }
  function load() {
    try {
      const saved = JSON.parse(localStorage.getItem("scholar_preferences") || "{}");
      for (const [key, values] of Object.entries(allowed))
        if (values.includes(saved[key])) preferences[key] = saved[key];
      // 20 was the default for every depth before the number could follow the depth.
      if (!saved.revised && saved.sources === "20") preferences.sources = "0";
      if (typeof saved.provider === "string") preferences.provider = saved.provider;
      preferences.motion = saved.motion === true;
    } catch {}
  }
  function applyAppearance() {
    const dark =
      preferences.theme === "dark" ||
      (preferences.theme === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
    const page = document.documentElement;
    page.dataset.theme = dark ? "dark" : "light";
    page.dataset.readingSize = preferences.reading;
    page.dataset.reduceMotion = String(preferences.motion);
    document.querySelector('meta[name="theme-color"]').content = dark ? "#0c0c0e" : "#ffffff";
    $("themeToggle").innerHTML = icons(dark ? "sun" : "moon");
    $("themeToggle").setAttribute("aria-label", `Switch to the ${dark ? "light" : "dark"} theme`);
  }
  function syncFields() {
    for (const [id, key] of Object.entries(fields)) $(id).value = preferences[key];
    $("reduceMotion").checked = preferences.motion;
    root.NoevraControls?.sync();
  }
  function setTheme(theme) {
    if (!allowed.theme.includes(theme)) return;
    preferences.theme = theme;
    applyAppearance();
    syncFields();
    save();
  }
  function applyDefaults() {
    setDepth(preferences.depth);
    $("languageSelect").value = preferences.language;
    $("citationSelect").value = preferences.citation;
    $("sourceLimit").value = preferences.sources;
    if (state.providers[preferences.provider])
      root.NoevraProviders?.selectProvider(preferences.provider);
    root.NoevraControls?.sync();
  }
  function settingsTab(name) {
    document
      .querySelectorAll("[data-settings-tab]")
      .forEach((button) =>
        button.setAttribute("aria-pressed", String(button.dataset.settingsTab === name)),
      );
    document
      .querySelectorAll("[data-settings-panel]")
      .forEach((panel) => (panel.hidden = panel.dataset.settingsPanel !== name));
    root.NoevraControls?.close();
  }
  function openSettings(tab) {
    if (tab) settingsTab(tab);
    syncFields();
    updateOAuthStatus();
    root.NoevraProviders?.checkAccounts();
    openDialog("settingsDialog");
    document
      .querySelector('[data-settings-tab][aria-pressed="true"]')
      ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  function markSection() {
    frame = 0;
    if (!headings.length || $("panelDocument").hidden || $("reportView").hidden) return;
    let active = headings[0];
    for (const heading of headings)
      if (heading.getBoundingClientRect().top <= 130) active = heading;
    if (scrollY > 0 && scrollY + innerHeight >= document.documentElement.scrollHeight - 4)
      active = headings.at(-1);
    $("reportToc")
      .querySelectorAll("a")
      .forEach((link) => {
        if (link.dataset.section === active.id) link.setAttribute("aria-current", "location");
        else link.removeAttribute("aria-current");
      });
  }
  function setupReportNavigation() {
    headings = [...$("reportArticle").querySelectorAll("h2[id]")];
    markSection();
  }
  function reducedMotion() {
    return preferences.motion || matchMedia("(prefers-reduced-motion: reduce)").matches;
  }
  function updateOAuthStatus() {
    root.NoevraProviders?.renderConnections();
  }
  function init() {
    load();
    applyAppearance();
    applyDefaults();
    syncFields();
    for (const [id, key] of Object.entries(fields))
      $(id).addEventListener("change", () => {
        preferences[key] = $(id).value;
        applyAppearance();
        save();
      });
    $("reduceMotion").addEventListener("change", () => {
      preferences.motion = $("reduceMotion").checked;
      applyAppearance();
      save();
    });
    document
      .querySelectorAll("[data-settings-tab]")
      .forEach((button) =>
        button.addEventListener("click", () => settingsTab(button.dataset.settingsTab)),
      );
    $("reportToc").addEventListener("click", (event) => {
      const link = event.target.closest("a");
      if (!link) return;
      // Section links scroll in place; the address keeps naming the investigation.
      event.preventDefault();
      const target = $(link.dataset.section);
      target.setAttribute("tabindex", "-1");
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "start", behavior: reducedMotion() ? "instant" : "smooth" });
    });
    const update = () => (frame ||= requestAnimationFrame(markSection));
    addEventListener("scroll", update, { passive: true });
    addEventListener("resize", update);
    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyAppearance);
  }
  root.NoevraWorkspace = {
    init,
    openSettings,
    keepProvider(provider) {
      preferences.provider = provider;
      save();
    },
    setTheme,
    applyDefaults,
    updateOAuthStatus,
    setupReportNavigation,
    reducedMotion,
    preferences,
  };
})(window);
