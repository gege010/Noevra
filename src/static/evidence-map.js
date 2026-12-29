/* The evidence landscape. Every claim is a point, and the surer it is, the higher it
   stands. The sources lie underneath; choosing a mark draws the lines between them. */
(function (root) {
  const LANES = {
    primary: { label: "Primary evidence" },
    independent: { label: "Independent checks" },
    counter: { label: "Counter-evidence" },
  };
  const STATUS = {
    supported: "Supported",
    contested: "Contested",
    unverified: "Unverified",
    stale: "Out of date",
  };
  const LEVELS = [
    ["high", "High certainty"],
    ["moderate", "Moderate certainty"],
    ["low", "Low certainty"],
    ["very low", "Very low certainty"],
  ];
  // Before findings are rated, and in reports that never were, claims stand by their sources.
  const COUNTS = [
    [3, "Three or more sources"],
    [2, "Two sources"],
    [1, "One source"],
  ];
  const STEP = 24,
    HEAD = 32,
    GAP = 6,
    INSET = 12;
  const esc = (value) =>
    String(value ?? "").replace(
      /[&<>"']/g,
      (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
    );
  const known = (status) => (STATUS[status] ? status : "unverified");
  /* Only passages for or against a claim bear on it. */
  const bearing = (claim) =>
    (claim?.evidence || []).filter((e) => ["supports", "weakens"].includes(e.stance));
  /* Sources that share data count once, where the run worked that out. */
  const backing = (claim) => {
    const found = new Set(
      bearing(claim).flatMap((e) => (e.stance === "supports" ? [e.source_id] : [])),
    ).size;
    return Number.isInteger(claim.independent) ? Math.min(claim.independent, found) : found;
  };
  const levelOf = (claim) => {
    const level = claim.certainty?.level;
    return LEVELS.some(([key]) => key === level) ? level : null;
  };
  /* The levels from the top down, and the one each claim stands on. */
  function levels(ranks) {
    const rated = ranks.some(([level]) => level);
    const rows = (rated ? LEVELS : COUNTS).map(([key, label]) => ({ key, label }));
    const rest = { key: "rest", label: rated ? "Not rated" : "No confirmed passage" };
    const keys = ranks.map(([level, count]) =>
      rated ? level || "rest" : count ? Math.min(count, 3) : "rest",
    );
    return { rows: keys.includes("rest") ? [...rows, rest] : rows, keys };
  }

  /* Status is carried by shape as well as colour. */
  function markShape(status, r = 7) {
    const at = `cx="0" cy="0" r="${r}"`;
    if (status === "supported") return `<circle class="mark-fill" ${at}/>`;
    if (status === "contested")
      return `<circle class="mark-line" ${at}/><path class="mark-half" d="M0 ${-r}a${r} ${r} 0 0 1 0 ${2 * r}z"/>`;
    if (status === "stale")
      return `<circle class="mark-line" ${at}/><path class="mark-stroke" d="M${-r * 0.7} ${r * 0.7}L${r * 0.7} ${-r * 0.7}"/>`;
    return `<circle class="mark-line" ${at}/>`;
  }
  function statusMark(status) {
    return `<svg class="status-mark ${known(status)}" viewBox="-9 -9 18 18" aria-hidden="true">${markShape(known(status))}</svg>`;
  }
  /* Which of the three directions of the search a source came from. */
  function laneMark(lane) {
    const on = Object.keys(LANES).indexOf(lane);
    if (on < 0) return "";
    return `<svg class="lane-mark" viewBox="0 0 20 19" aria-hidden="true">${[3, 10, 17].map((x, i) => `<circle${i === on ? ' class="on"' : ""} cx="${x}" cy="9.5" r="${i === on ? 3 : 1.7}"/>`).join("")}</svg>`;
  }
  /* A whole report at a glance: how many claims stand on each level. */
  function thumb(map, kind = "") {
    const claims = map?.claims || [];
    const { rows, keys } = levels(claims.map(([, level, count]) => [level, count]));
    const counts = rows.map(({ key }) => keys.filter((k) => k === key).length);
    const most = Math.max(1, ...counts);
    const high = 60 / Math.max(4, rows.length),
      top = (60 - high * rows.length) / 2;
    const bars = rows.map(({ key }, i) => {
      const y = (top + i * high + 2.5).toFixed(1),
        h = (high - 5).toFixed(1);
      const bar = (width, name) =>
        `<rect class="${name}" x="1" y="${y}" width="${width.toFixed(1)}" height="${h}" rx="${(h / 2).toFixed(1)}"/>`;
      const contested = claims.filter(([status], n) => keys[n] === key && status === "contested").length;
      const full = counts[i] ? 10 + (counts[i] / most) * 64 : 0;
      return (
        bar(74, "track") +
        (full ? bar(full, "supported") : "") +
        (contested ? bar(Math.max(10, (full * contested) / counts[i]), "contested") : "")
      );
    });
    return `<svg class="map-thumb${map ? "" : " blank"}${kind ? ` ${kind}` : ""}" viewBox="0 0 76 60" aria-hidden="true">${bars.join("")}</svg>`;
  }

  function layout(sources, claims, { width = 520, questions = [] } = {}) {
    const { rows, keys } = levels(claims.map((claim) => [levelOf(claim), backing(claim)]));
    const asked = (claim) =>
      questions[claim.question - 1] ? claim.question - 1 : questions.length;
    const stray = questions.length && claims.some((c) => asked(c) === questions.length);
    let names = [...questions.map((text) => ({ text })), ...(stray ? [{ text: "Other claims" }] : [])];
    // Columns need room for their name and three points side by side.
    const split = questions.length > 1 && (width - 2 * INSET) / names.length >= 3 * STEP;
    if (!split) names = [{ text: "" }];
    const wide = (width - 2 * INSET) / names.length;
    const across = Math.max(1, Math.floor(wide / STEP));
    const order = claims
      .map((claim, i) => i)
      .sort(
        (a, b) =>
          asked(claims[a]) - asked(claims[b]) ||
          (claims[b].status === "contested") - (claims[a].status === "contested") ||
          backing(claims[b]) - backing(claims[a]),
      );
    const points = [];
    let y = 0;
    const bands = rows.map(({ key, label }) => {
      const cells = names.map((_, n) =>
        order.filter((i) => keys[i] === key && (!split || asked(claims[i]) === n)),
      );
      const deep = Math.max(1, ...cells.map((cell) => Math.ceil(cell.length / across)));
      const band = { key, label, y, height: HEAD + deep * STEP + 8, count: cells.flat().length };
      cells.forEach((cell, n) => {
        // One group reads from the left; columns gather around their own middle.
        const span = split ? Math.min(across, cell.length) * STEP : across * STEP;
        const left = split ? INSET + wide * n + (wide - span) / 2 : INSET;
        cell.forEach((i, k) => {
          points[i] = [
            left + ((k % across) + 0.5) * STEP,
            y + HEAD + (Math.floor(k / across) + 0.5) * STEP,
          ];
        });
      });
      y += band.height + GAP;
      return band;
    });
    const columns = split
      ? names.map(({ text }, n) => ({ text, x: INSET + wide * (n + 0.5), y: y + 14, wide }))
      : [];
    if (split) y += 30;
    const title = y + 24;
    // Sources close up a little when that keeps them on one line.
    const room = width - INSET;
    const pitch = Math.max(STEP, Math.min(STEP + 3, room / Math.max(1, sources.length)));
    const gap = pitch * sources.length <= room ? pitch : STEP + 3;
    const line = Math.max(1, Math.floor(room / gap + 0.001));
    const chips = sources.map((_, i) => [
      INSET + ((i % line) + 0.5) * gap - 2,
      title + 24 + Math.floor(i / line) * (STEP + 3),
    ]);
    const height = sources.length ? chips.at(-1)[1] + 18 : y;
    return { width, height, bands, points, columns, chips, title };
  }
  function describe(sources, claims) {
    const counts = Object.keys(STATUS)
      .map((status) => [status, claims.filter((c) => known(c.status) === status).length])
      .filter(([, count]) => count)
      .map(([status, count]) => `${count} ${STATUS[status].toLowerCase()}`);
    return `${sources.length} sources, ${claims.length} claims${counts.length ? `: ${counts.join(", ")}` : ""}.`;
  }

  function svg(sources, claims, options = {}) {
    const place = layout(sources, claims, options);
    const { width, height, bands, points, columns, chips, title } = place;
    const used = new Set(claims.flatMap((c) => bearing(c).map((e) => e.source_id)));
    const move = ([x, y]) => `transform="translate(${x.toFixed(1)} ${y.toFixed(1)})"`;
    const levelsDrawn = bands
      .map(
        (band, i) =>
          `<g class="band"><rect x="0" y="${band.y}" width="${width}" height="${band.height}" rx="14" fill-opacity="${[0.08, 0.055, 0.035, 0.02, 0.012][bands.length === 3 && i ? i + 1 : i]}"/><text x="14" y="${band.y + 21}">${band.label} <tspan>${band.count || ""}</tspan></text></g>`,
      )
      .join("");
    const heads = columns
      .map(
        ({ text, x, y, wide }, n) =>
          `<g class="column" data-question="${n}" role="button" tabindex="-1" aria-label="${esc(text)}"><rect class="hit" x="${(x - wide / 2).toFixed(1)}" y="${y - 16}" width="${wide.toFixed(1)}" height="28" rx="14"/><text x="${x.toFixed(1)}" y="${y + 3}" text-anchor="middle">${text === "Other claims" ? "Other" : `${wide >= 84 ? "Question " : "Q"}${n + 1}`}</text></g>`,
      )
      .join("");
    const stations = sources
      .map((s, index) => {
        const cited = used.has(s.source_id);
        return `<g class="station${cited ? " used" : ""}" data-index="${index}" role="button" tabindex="-1" aria-label="${esc(`Source ${index + 1}: ${s.title || "Untitled source"}`)}" ${move(chips[index])}><circle class="hit" r="13.5"/><circle class="dot" r="11"/><text y="4" text-anchor="middle">${index + 1}</text></g>`;
      })
      .join("");
    const marks = claims
      .map((claim, index) => {
        const status = known(claim.status);
        const r = 6.5 + 1.4 * Math.min(3, Math.max(0, backing(claim) - 1));
        return `<g class="claim-point ${status}" data-claim="${index}" role="button" tabindex="-1" aria-label="${esc(`${STATUS[status]}: ${claim.claim}`)}" ${move(points[index])}><circle class="hit" r="12"/><circle class="halo" r="${r + 3.5}"/>${markShape(status, r)}</g>`;
      })
      .join("");
    return `<svg class="evidence-map" viewBox="0 0 ${width} ${height.toFixed(0)}" role="group" aria-label="Evidence map. ${esc(describe(sources, claims))}">${levelsDrawn}${heads}${sources.length ? `<text class="floor" x="14" y="${title}">Sources <tspan>${sources.length}</tspan></text>` : ""}<g class="sights"></g>${stations}${marks}</svg>`;
  }

  const RESTING = "Choose a claim or a source to see what connects them.";
  function mount(host, sources, claims, options = {}) {
    host.mapObserver?.disconnect();
    host.innerHTML = '<div class="map-drawing"></div><p class="map-reading"></p>';
    const [frame, reading] = host.children;
    const questions = options.questions || [];
    const nameOf = (claim, i) => claim.claim_id || `n${i}`;
    let drawing,
      place,
      width = 0,
      selected = null;

    /* Lines from claims to the sources that bear on them. */
    function connect(indexes, only) {
      const lines = indexes.flatMap((i) => {
        const seen = new Set();
        return bearing(claims[i]).flatMap((e) => {
          const s = sources.findIndex((source) => source.source_id && source.source_id === e.source_id);
          if (s < 0 || (only !== undefined && s !== only) || seen.has(s + e.stance)) return [];
          seen.add(s + e.stance);
          const [x, y] = place.points[i],
            [chip, v] = place.chips[s];
          // A source that speaks for and against a claim shows both lines.
          const u = chip + (e.stance === "weakens" ? 4 : 0);
          const bend = (v - y) * 0.55;
          return `<path class="sight ${e.stance}" d="M${x.toFixed(1)} ${y.toFixed(1)}C${x.toFixed(1)} ${(y + bend).toFixed(1)} ${u.toFixed(1)} ${(v - bend).toFixed(1)} ${u.toFixed(1)} ${(v - 11).toFixed(1)}"/>`;
        });
      });
      drawing.querySelector(".sights").innerHTML = lines.join("");
    }
    function light(lit, on, { source, question } = {}) {
      drawing.classList.toggle("focused", Boolean(lit));
      const ids = new Set((on || []).flatMap((i) => bearing(claims[i]).map((e) => e.source_id)));
      drawing.querySelectorAll(".claim-point").forEach((n) => {
        n.classList.toggle("lit", Boolean(lit?.has(Number(n.dataset.claim))));
        n.classList.toggle("on", Boolean(on?.includes(Number(n.dataset.claim))));
      });
      drawing.querySelectorAll(".station").forEach((n) => {
        const index = Number(n.dataset.index);
        n.classList.toggle("on", source === undefined ? ids.has(sources[index].source_id) : index === source);
      });
      drawing
        .querySelectorAll(".column")
        .forEach((n) => n.classList.toggle("on", Number(n.dataset.question) === question));
    }
    function show(index) {
      const claim = claims[index];
      light(claim && new Set([index]), claim && [index]);
      connect(claim ? [index] : []);
      reading.innerHTML = claim
        ? `${statusMark(claim.status)}<span>${esc(claim.claim)}</span>`
        : esc(options.caption || RESTING);
    }
    /* A source lights every claim it bears on, for or against. */
    function showSource(index) {
      const id = sources[index].source_id;
      const met = claims.flatMap((claim, n) =>
        id && bearing(claim).some((e) => e.source_id === id) ? [n] : [],
      );
      light(new Set(met), null, { source: index });
      connect(met, index);
      reading.innerHTML = `<b>${index + 1}</b><span>${esc(sources[index].title || "Untitled source")}<small>${met.length ? `Bears on ${met.length} claim${met.length === 1 ? "" : "s"}` : "Read, but no claim rests on it"}</small></span>`;
    }
    function showQuestion(n) {
      const met = claims.flatMap((claim, i) =>
        (questions[claim.question - 1] ? claim.question - 1 : questions.length) === n ? [i] : [],
      );
      light(new Set(met), null, { question: n });
      connect([]);
      reading.innerHTML = `<span>${esc(place.columns[n].text)}<small>${met.length ? `${met.length} claim${met.length === 1 ? "" : "s"}` : "No claim reached this question"}</small></span>`;
    }
    const markOf = (event) => event.target.closest(".claim-point, .station, .column");
    function preview(node) {
      if (!node) show(selected);
      else if (node.dataset.claim) show(Number(node.dataset.claim));
      else if (node.dataset.index) showSource(Number(node.dataset.index));
      else showQuestion(Number(node.dataset.question));
    }
    function choose(node) {
      if (node.dataset.claim) {
        selected = Number(node.dataset.claim);
        options.onSelect?.(selected);
      } else if (node.dataset.index) options.onSource?.(Number(node.dataset.index));
      else options.onQuestion?.(Number(node.dataset.question));
    }
    const middle = (node) => {
      const box = node.querySelector(".hit").getBoundingClientRect();
      return [box.x + box.width / 2, box.y + box.height / 2];
    };
    /* The map is one stop for the Tab key. Arrows move to the nearest mark that way. */
    function step(node, [dx, dy]) {
      const [x, y] = middle(node);
      let best = null,
        least = Infinity;
      for (const other of drawing.querySelectorAll("[role=button]")) {
        const [u, v] = middle(other);
        const ahead = (u - x) * dx + (v - y) * dy,
          aside = Math.abs((u - x) * dy) + Math.abs((v - y) * dx);
        if (other === node || ahead < 4 || ahead + aside * 2.5 >= least) continue;
        least = ahead + aside * 2.5;
        best = other;
      }
      best?.focus({ preventScroll: true });
    }
    const WAYS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    function rove(node) {
      drawing.querySelector('[tabindex="0"]')?.setAttribute("tabindex", "-1");
      node?.setAttribute("tabindex", "0");
    }
    frame.addEventListener("pointerover", (event) => preview(markOf(event)));
    frame.addEventListener("pointerleave", () => show(selected));
    frame.addEventListener("focusin", (event) => {
      rove(markOf(event));
      preview(markOf(event));
    });
    frame.addEventListener("focusout", () => show(selected));
    frame.addEventListener("click", (event) => markOf(event) && choose(markOf(event)));
    frame.addEventListener("keydown", (event) => {
      const node = markOf(event);
      if (!node || !(WAYS[event.key] || ["Enter", " "].includes(event.key))) return;
      event.preventDefault();
      if (WAYS[event.key]) step(node, WAYS[event.key]);
      else choose(node);
    });

    function draw() {
      width = Math.round(Math.max(240, frame.clientWidth || 520));
      place = layout(sources, claims, { width, questions });
      frame.innerHTML = svg(sources, claims, { width, questions });
      drawing = frame.firstElementChild;
      rove(drawing.querySelector(".claim-point, .station"));
      show(selected);
    }
    draw();
    /* Claims travel from where they last stood; new ones rise into place. */
    const before = host.mapPlaces;
    host.mapPlaces = new Map(claims.map((claim, i) => [nameOf(claim, i), place.points[i]]));
    if (options.animate)
      drawing.querySelectorAll(".claim-point").forEach((node, n) => {
        const i = Number(node.dataset.claim);
        const [x, y] = place.points[i];
        const from = before?.get(nameOf(claims[i], i));
        const [u, v] = from || [x, place.title];
        if (matchMedia("(prefers-reduced-motion: reduce)").matches || window.NoevraWorkspace?.reducedMotion()) return;
        node.animate(
          [
            { transform: `translate(${u}px, ${v}px)`, opacity: from ? 1 : 0 },
            { transform: `translate(${x}px, ${y}px)`, opacity: 1 },
          ],
          { duration: 700, delay: from ? 0 : n * 18, easing: "cubic-bezier(0.25, 0.8, 0.25, 1)", fill: "backwards" },
        );
      });
    host.mapObserver = new ResizeObserver(() => {
      if (frame.clientWidth && Math.abs(frame.clientWidth - width) > 1) draw();
    });
    host.mapObserver.observe(frame);
    return {
      select(index) {
        selected = index;
        show(index);
      },
    };
  }

  const api = { bearing, mount, svg, layout, thumb, laneMark, statusMark, STATUS, LANES, known };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.NoevraMap = api;
})(typeof window === "undefined" ? {} : window);
