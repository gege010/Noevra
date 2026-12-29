/* Account connections and live catalogs. Secrets exist only in this tab. */
(function (root) {
  const catalogs = {},
    versions = {};
  let editing = null,
    capabilities = {};
  const connection = (provider) => state.connections[provider] || {};
  // A plan reached through the vendor's own program on this computer.
  const account = (provider) => state.providers[provider]?.account;
  const local = (provider) => ["ollama", "custom"].includes(provider);
  const connected = (provider) => Boolean(catalogs[provider]?.models?.length);
  // Something to talk to exists already: a key, a sign-in or a program on this computer.
  const reachable = (provider) =>
    Boolean(connection(provider).key || state.providers[provider]?.configured_in_backend);
  const onThisComputer = () => ["127.0.0.1", "localhost"].includes(location.hostname);
  function status(provider) {
    const saved = connection(provider),
      catalog = catalogs[provider];
    if (saved.expires_at && saved.expires_at * 1000 <= Date.now())
      return "Session expired. Sign in again.";
    if (catalog?.loading) return "Checking…";
    if (catalog?.error)
      return local(provider) && !saved.endpoint ? "Not running on this computer" : catalog.error;
    if (catalog?.models && !catalog.models.length) return "Connected, but it offers no models";
    if (catalog?.models)
      return catalog.plan
        ? `Connected with your ${catalog.plan}`
        : `Connected, ${catalog.models.length} ${catalog.models.length === 1 ? "model" : "models"}`;
    if (account(provider))
      return !account(provider).allowed
        ? "Only when Noevra runs on your own computer"
        : state.providers[provider].configured_in_backend
          ? "Found on this computer"
          : "Not installed on this computer";
    return saved.key ? "Key added" : state.providers[provider]?.configured_in_backend ? "Key found in .env" : "Not connected";
  }
  function renderConnections() {
    const row = ([id, info]) => {
      const ready = connected(id);
      // What the provider is comes first; its state is said only when there is one.
      const said = status(id) === "Not connected" ? "" : `<small class="provider-state">${esc(status(id))}</small>`;
      return `<button class="provider-row${ready ? " ready" : ""}" data-connect-provider="${esc(id)}"><svg class="station-mark" viewBox="0 0 22 20" aria-hidden="true"><circle cx="11" cy="10" r="6"/></svg><span><strong>${esc(info.name)}</strong><small>${esc(info.about || "")}</small>${said}</span><span class="row-action">${ready ? "Choose model" : "Connect"}</span></button>`;
    };
    const groups = [
      ["Use your subscription", ([id]) => account(id)],
      ["Use an API key, billed per use", ([id]) => !account(id) && !local(id)],
      ["Use a model on your own computer", ([id]) => local(id)],
    ];
    $("providerConnections").innerHTML = groups
      .map(([title, belongs]) => [title, Object.entries(state.providers).filter(belongs)])
      .filter(([, entries]) => entries.length)
      .map(
        ([title, entries]) =>
          `<section class="provider-group"><h4>${title}</h4>${entries.map(row).join("")}</section>`,
      )
      .join("");
  }
  // Listing models costs nothing, so whatever can already answer connects by itself.
  function checkAccounts() {
    for (const id of Object.keys(state.providers)) {
      const missed = local(id) && catalogs[id]?.error;
      if ((!catalogs[id] || missed) && (reachable(id) || (local(id) && onThisComputer()))) discover(id);
    }
  }
  /* The investigation offers only what can answer now; the rest is one button away. */
  function renderProviders() {
    const ids = Object.keys(state.providers).filter(
      (id) => id === state.provider || connected(id) || (reachable(id) && !catalogs[id]?.error),
    );
    $("providerSelect").innerHTML = ids
      .map((id) => `<option value="${esc(id)}">${esc(state.providers[id].name)}</option>`)
      .join("");
    $("providerSelect").value = state.provider;
  }
  // "Qwen/Qwen3.8-27B" is a model with its publisher in front; the model is what people choose.
  function modelLabel(model, all = []) {
    const plain = (m) => String(m.name || m.id).split("/").pop();
    const name = plain(model) === model.id ? shortModel(model.id) : plain(model);
    return all.filter((m) => plain(m) === plain(model)).length > 1 ? `${name} (${model.id})` : name;
  }
  function chosenName() {
    const found = catalogs[state.provider]?.models?.find((m) => m.id === state.model);
    return found ? modelLabel(found) : shortModel(state.model);
  }
  function renderReadiness() {
    const loading = Boolean(catalogs[state.provider]?.loading);
    $("connectionHint").hidden = Boolean(state.model);
    $("connectionHintText").textContent = loading
      ? "Finding models available to your account…"
      : "Noevra needs a language model to work with.";
    $("connectWorkspaceBtn").hidden = loading;
  }
  function renderModels() {
    const catalog = catalogs[state.provider],
      rows = catalog?.models || [];
    const selected = connection(state.provider).model || state.model;
    renderProviders();
    $("modelSelect").innerHTML = rows.length
      ? rows
          .map((m) => `<option value="${esc(m.id)}">${esc(modelLabel(m, rows))}</option>`)
          .join("")
      : `<option value="">${catalog?.loading ? "Loading models…" : "Not connected yet"}</option>`;
    $("modelSelect").disabled = !rows.length;
    $("modelSelect").value = rows.some((m) => m.id === selected)
      ? selected
      : rows[0]?.id || "";
    // A list of models already says the connection works.
    $("catalogStatus").textContent = status(state.provider);
    $("catalogStatus").hidden = connected(state.provider) && !catalog.plan;
    $("manageConnectionBtn").textContent = connected(state.provider)
      ? "Connection settings"
      : `Connect ${state.providers[state.provider]?.name || "a provider"}`;
    if (!catalog?.loading) selectModel();
    renderReadiness();
    root.NoevraControls?.sync();
  }
  function selectModel(commitSelection = false) {
    if (!state.provider) return;
    const saved = (state.connections[state.provider] ||= {});
    saved.custom = $("customModel").value.trim();
    if ($("modelSelect").value && (commitSelection === true || !saved.model))
      saved.model = $("modelSelect").value;
    if (commitSelection === true && saved.model)
      write("models", { ...read("models"), [state.provider]: saved.model });
    state.model =
      saved.custom ||
      (catalogs[state.provider]?.loading ? "" : saved.model) ||
      "";
    renderReadiness();
    $("composerModel").textContent = state.model ? chosenName() : "Choose model";
    // A stopped investigation says who would go on with it.
    $("resumeModel").textContent = state.model ? chosenName() : "the model you choose";
  }
  function selectProvider(provider) {
    if (!state.providers[provider]) return;
    state.provider = provider;
    $("customModel").value = connection(provider).custom || "";
    state.model = connection(provider).model || "";
    renderModels();
    renderConnections();
    if (
      !catalogs[provider] &&
      (connection(provider).key ||
        state.providers[provider].configured_in_backend ||
        ["ollama", "custom"].includes(provider))
    )
      discover(provider);
  }
  async function discover(provider) {
    const version = (versions[provider] = (versions[provider] || 0) + 1);
    catalogs[provider] = { loading: true };
    if (provider === state.provider) {
      state.model = "";
      renderModels();
    }
    renderConnections();
    const saved = connection(provider);
    try {
      if (saved.expires_at && saved.expires_at * 1000 <= Date.now())
        throw new Error("Session expired. Reconnect this account.");
      const data = await request(`/api/v1/providers/${provider}/models`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          api_key: saved.key || null,
          auth_type: saved.auth === "oauth" ? "oauth" : "api_key",
          base_url: saved.endpoint || null,
        }),
      });
      if (version !== versions[provider]) return;
      catalogs[provider] = { models: data.models, plan: data.plan, checkedAt: Date.now() };
      if (account(provider)) state.providers[provider].configured_in_backend = true;
      if (!data.models.some((m) => m.id === saved.model)) {
        const chosen = read("models")[provider];
        (state.connections[provider] ||= {}).model =
          data.models.find((m) => m.id === chosen)?.id ||
          // Earlier versions kept "sonnet"; it now has its full name.
          (chosen && data.models.find((m) => m.id.startsWith(`claude-${chosen}-`))?.id) ||
          data.models.find(
            (m) => m.id === state.providers[provider].default_model,
          )?.id ||
          data.models[0]?.id ||
          "";
      }
    } catch (error) {
      if (version !== versions[provider]) return;
      catalogs[provider] = {
        error:
          error.message ||
          "Cannot retrieve models. Check the connection and retry.",
      };
      (state.connections[provider] ||= {}).model = "";
    }
    if (provider === state.provider) renderModels();
    else renderProviders();
    renderConnections();
    root.NoevraControls?.sync();
    if (editing === provider) renderDialogState(provider);
  }
  function renderAccount(provider) {
    const plan = account(provider);
    $("accountConnection").hidden = !plan;
    $("keyConnection").hidden = Boolean(plan);
    $("checkAccountBtn").hidden = !plan?.allowed || connected(provider);
    if (!plan) return;
    const { name, configured_in_backend: installed } = state.providers[provider];
    const ready = connected(provider);
    $("accountIntro").textContent = ready
      ? `Noevra asks ${name} on this computer to do the thinking. It counts toward your ${plan.plan}, like any other use of ${name}.`
      : `You sign in once in ${name} itself. Noevra never sees your password or sign-in token.`;
    $("accountSteps").hidden = ready || !plan.allowed;
    $("accountInstall").hidden = installed;
    $("accountInstallLink").textContent = `Install ${name}`;
    $("accountInstallLink").href = plan.install;
    $("accountCommand").textContent = plan.sign_in;
    $("accountDocs").href = plan.docs;
    $("accountDocs").textContent = `How ${name} handles sign-in`;
    $("checkAccountBtn").disabled = Boolean(catalogs[provider]?.loading);
  }
  function renderDialogState(provider) {
    const ready = connected(provider),
      busy = Boolean(catalogs[provider]?.loading);
    $("connectionStatus").textContent = status(provider);
    $("connectionStatus").hidden = status(provider) === "Not connected";
    renderAccount(provider);
    $("useProviderBtn").hidden = !ready || !account(provider);
    $("saveProviderBtn").disabled = busy;
    $("saveProviderBtn").textContent = busy ? "Connecting…" : ready ? "Reconnect" : "Connect";
    $("saveProviderBtn").className = ready ? "secondary-button" : "solid-button";
    $("disconnectProviderBtn").hidden = !ready || !connection(provider).key;
    $("connectionStatus").dataset.failed = String(Boolean(catalogs[provider]?.error));
  }
  function openConnection(provider) {
    if (!state.providers[provider]) {
      notify(
        "Provider settings are unavailable. Refresh the workspace to reconnect.",
        true,
      );
      return;
    }
    editing = provider;
    for (const id of ["modelDialog", "settingsDialog"]) $(id).close();
    const info = state.providers[provider],
      saved = connection(provider);
    $("connectionTitle").textContent = info.name;
    $("connectionAbout").textContent = info.about || "";
    $("keyField").hidden = local(provider);
    $("apiKeyInput").value = saved.auth === "oauth" ? "" : saved.key || "";
    $("apiKeyInput").type = "password";
    $("revealKeyBtn").textContent = "Show";
    $("revealKeyBtn").setAttribute("aria-pressed", "false");
    $("revealKeyBtn").setAttribute("aria-label", "Show API key");
    $("keyNote").textContent = info.configured_in_backend
      ? "Noevra already has a key in its .env file. Paste another one to use it in this tab instead."
      : `Kept in this tab until you reload. To stay connected, add it to the .env file as ${info.env}.`;
    $("getProviderLink").href = info.get || "#";
    $("getProviderLink").textContent = local(provider)
      ? `Get ${provider === "ollama" ? "Ollama" : "LM Studio"}`
      : "Get a key";
    $("baseUrlInput").value =
      saved.endpoint ||
      (provider === "ollama"
        ? "http://localhost:11434/v1"
        : "http://localhost:1234/v1");
    $("endpointField").hidden = !local(provider);
    $("endpointNote").textContent = `Start ${provider === "ollama" ? "Ollama" : "the server"}, then connect. Change the address only if you changed it there.`;
    // Sign-in that cannot work here would only be a dead button.
    const signIn =
      info.oauth?.supported &&
      (provider !== "gemini" || capabilities.gemini?.configured) &&
      (provider !== "openai" ||
        (location.protocol === "http:" && location.hostname === "127.0.0.1"));
    $("oauthConnection").hidden = !signIn;
    $("oauthStatus").textContent = info.oauth?.note || "";
    $("connectProviderLabel").textContent = `Sign in with ${{ openai: "ChatGPT", gemini: "Google" }[provider] || info.name}`;
    renderDialogState(provider);
    if (!catalogs[provider] && reachable(provider)) discover(provider);
    openDialog("connectionDialog");
  }
  function useProvider(provider) {
    $("connectionDialog").close();
    $("settingsDialog").close();
    chooseProvider(provider);
    openModelSettings();
  }
  // The provider a person picks is the one the next visit starts with.
  function chooseProvider(provider) {
    selectProvider(provider);
    root.NoevraWorkspace.keepProvider(provider);
  }
  async function connectOAuth() {
    const provider = editing;
    try {
      const pending = await root.NoevraOAuth.createPKCE();
      pending.provider = provider;
      pending.nonce = crypto.randomUUID();
      pending.redirect_uri = location.origin + location.pathname;
      pending.draft = $("queryInput").value;
      let target;
      if (provider === "openrouter")
        target = root.NoevraOAuth.authorizationUrl(
          pending.redirect_uri,
          pending.challenge,
          pending.state,
        );
      else {
        const url = new URL(
          provider === "openai"
            ? "https://auth.openai.com/api/accounts/authorize"
            : "https://accounts.google.com/o/oauth2/v2/auth",
        );
        const params = {
          response_type: "code",
          client_id:
            provider === "openai"
              ? localStorage.getItem("noevra_openai_client_id") ||
                capabilities[provider].client_id
              : capabilities[provider].client_id,
          redirect_uri: pending.redirect_uri,
          state: pending.state,
          code_challenge: pending.challenge,
          code_challenge_method: "S256",
        };
        if (provider === "openai") {
          const host = root.NoevraOAuth.hostId(localStorage.getItem("noevra_host_id"));
          localStorage.setItem("noevra_host_id", host);
          // The name belongs to the first registration only.
          if (params.client_id === "dynamic_agent_client") params.agent_name_hint = "Noevra";
          Object.assign(params, {
            nonce: pending.nonce,
            scope:
              "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
            resource: "https://api.openai.com/v1",
            ext_agent_host_id: host,
          });
        } else
          Object.assign(params, {
            scope: "https://www.googleapis.com/auth/cloud-platform",
            prompt: "consent",
            access_type: "online",
          });
        pending.client_id = params.client_id;
        url.search = new URLSearchParams(params);
        target = url.href;
      }
      sessionStorage.setItem("scholar_oauth_pending", JSON.stringify(pending));
      location.assign(target);
    } catch (error) {
      notify(error.message || "Cannot begin authorization.", true);
    }
  }
  async function handleCallback() {
    const params = new URLSearchParams(location.search);
    if (!params.has("code") && !params.has("error")) return;
    let pending;
    try {
      pending = JSON.parse(sessionStorage.getItem("scholar_oauth_pending"));
    } catch {}
    sessionStorage.removeItem("scholar_oauth_pending");
    const code = params.get("code"),
      returnedState = params.get("state"),
      clientId = params.get("client_id"),
      error = params.get("error");
    for (const key of [
      "code",
      "state",
      "client_id",
      "error",
      "error_description",
    ])
      params.delete(key);
    history.replaceState(
      null,
      "",
      location.pathname + (params.size ? "?" + params : "") + location.hash,
    );
    if (pending?.draft) $("queryInput").value = pending.draft;
    if (error || !root.NoevraOAuth.validatePending(pending, returnedState)) {
      notify(
        "Sign-in was cancelled, expired or did not match this tab. Reconnect from Settings.",
        true,
      );
      return;
    }
    const provider = pending.provider || "openrouter";
    if (!["openai", "gemini", "openrouter"].includes(provider)) return;
    try {
      if (
        provider === "openai" &&
        pending.client_id !== "dynamic_agent_client" &&
        clientId &&
        pending.client_id !== clientId
      )
        throw new Error("The returned client ID did not match this sign-in.");
      const issuedId =
        clientId ||
        (pending.client_id !== "dynamic_agent_client" ? pending.client_id : "");
      const body = { code, code_verifier: pending.verifier };
      if (provider !== "openrouter")
        Object.assign(body, {
          redirect_uri: pending.redirect_uri,
          nonce: pending.nonce,
          client_id: issuedId || "",
        });
      const result = await request(
        provider === "openrouter"
          ? "/api/v1/auth/openrouter/exchange"
          : `/api/v1/auth/oauth/${provider}/exchange`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
      );
      if (provider === "openai" && result.client_id)
        localStorage.setItem("noevra_openai_client_id", result.client_id);
      state.connections[provider] = {
        key: result.key,
        auth: "oauth",
        expires_at: result.expires_at,
      };
      delete catalogs[provider];
      useProvider(provider);
      notify(
        `${displayProvider(provider)} connected. Choose a model.`,
      );
    } catch (error) {
      notify(error.message, true);
    }
  }
  async function unlock() {
    try {
      const response = await request("/api/v1/session");
      $("lockWorkspaceBtn").hidden = !response.required;
      if (response.authenticated) {
        document.body.classList.remove("workspace-locked");
        capabilities = await request("/api/v1/auth/capabilities");
        return true;
      }
      requireUnlock();
      return false;
    } catch {
      notify("Cannot reach the workspace. Refresh to retry.", true);
      return false;
    }
  }
  function requireUnlock() {
    stopObservation();
    if ($("unlockDialog").open) return;
    document
      .querySelectorAll("dialog[open]")
      .forEach((dialog) => dialog.close());
    document.body.classList.add("workspace-locked");
    openDialog("unlockDialog");
  }
  function init() {
    $("lockWorkspaceBtn").addEventListener("click", async () => {
      try {
        await request("/api/v1/session", { method: "DELETE" });
        sessionStorage.removeItem("scholar_oauth_pending");
        location.reload();
      } catch (error) {
        notify(
          "Could not lock the workspace. Check the connection and retry.",
          true,
        );
      }
    });
    $("useProviderBtn").addEventListener("click", () => useProvider(editing));
    $("connectAnotherBtn").addEventListener("click", () => {
      $("modelDialog").close();
      root.NoevraWorkspace.openSettings("connections");
    });
    $("manageConnectionBtn").addEventListener("click", () =>
      openConnection(state.provider),
    );
    $("providerConnections").addEventListener("click", (event) => {
      const id = event.target.closest("[data-connect-provider]")?.dataset
        .connectProvider;
      if (id) connected(id) ? useProvider(id) : openConnection(id);
    });
    $("backToConnections").addEventListener("click", () => {
      $("connectionDialog").close();
      root.NoevraWorkspace.openSettings("connections");
    });
    $("keyConnection").addEventListener("submit", async (event) => {
      event.preventDefault();
      const provider = editing,
        previous = connection(provider),
        key = $("apiKeyInput").value.trim();
      if (!key && !local(provider) && !reachable(provider)) {
        $("connectionStatus").hidden = false;
        $("connectionStatus").textContent = "Paste a key first.";
        $("apiKeyInput").focus();
        return;
      }
      state.connections[provider] = {
        ...previous,
        ...(key
          ? { key, auth: "key", expires_at: null }
          : previous.auth !== "oauth"
            ? { key: "", auth: "key" }
            : {}),
        endpoint: local(provider) ? $("baseUrlInput").value.trim() : "",
      };
      await discover(provider);
      if (connected(provider) && editing === provider && $("connectionDialog").open) useProvider(provider);
    });
    $("connectProviderBtn").addEventListener("click", connectOAuth);
    $("checkAccountBtn").addEventListener("click", async () => {
      const provider = editing;
      await discover(provider);
      if (connected(provider) && editing === provider && $("connectionDialog").open) useProvider(provider);
    });
    $("copyCommandBtn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("accountCommand").textContent);
        notify("Command copied. Paste it in a terminal.");
      } catch {
        notify("Copying is blocked here. Select the command and copy it.", true);
      }
    });
    $("disconnectProviderBtn").addEventListener("click", () => {
      state.connections[editing] = {};
      versions[editing] = (versions[editing] || 0) + 1;
      delete catalogs[editing];
      if (state.provider === editing) selectProvider(editing);
      openConnection(editing);
      renderConnections();
      notify(
        "Disconnected. The key itself still works until you delete it at the provider.",
      );
    });
    $("unlockDialog").addEventListener("cancel", (event) =>
      event.preventDefault(),
    );
    $("unlockForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      try {
        await request("/api/v1/session", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ password: $("workspacePassword").value }),
        });
        $("workspacePassword").value = "";
        $("unlockDialog").close();
        document.body.classList.remove("workspace-locked");
        await Promise.allSettled([loadProviders(), loadJobs()]);
        capabilities = await request("/api/v1/auth/capabilities");
        await handleCallback();
        route();
      } catch (error) {
        $("unlockError").textContent = error.message;
      }
    });
  }
  root.NoevraProviders = {
    init,
    unlock,
    selectProvider,
    chooseProvider,
    selectModel,
    renderConnections,
    checkAccounts,
    handleCallback,
    requireUnlock,
  };
})(window);
