/* The sightline map. Sources stand on the edges of a triangle, one corner per search
   lane. A claim sits between the sources that bear on it, so a claim backed from
   several directions moves to the middle and a claim with one source stays beside it. */
(function (root) {
  const WIDTH = 640,
    HEIGHT = 560;
  const LANES = {
    primary: { label: "Primary evidence", corner: [320, 58], text: [320, 14, "middle"] },
    independent: { label: "Independent checks", corner: [56, 490], text: [30, 542, "start"] },
    counter: { label: "Counter-evidence", corner: [584, 490], text: [610, 542, "end"] },
  };
  const ORDER = ["primary", "independent", "counter"];
  const CENTER = [320, 346];
  const STATUS = {
    supported: "Supported",
    contested: "Contested",
    unverified: "Unverified",
    stale: "Out of date",
  };
  const esc = (value) =>
    String(value ?? "").replace(
      /[&<>"']/g,
      (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
    );
  const known = (status) => (STATUS[status] ? status : "unverified");
  /* Only passages for or against a claim are sightings of it. */
  const bearing = (claim) =>
    (claim?.evidence || []).filter((e) => ["supports", "weakens"].includes(e.stance));
  // Older investigations saved sources without identifiers.
  const idOf = (source, index) => source.source_id || `old-${index}`;
  const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
  const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

  /* Status is carried by shape as well as colour. */
  function markShape(status, x = 0, y = 0, r = 7) {
    const at = `cx="${x}" cy="${y}" r="${r}"`;
    if (status === "supported") return `<circle class="mark-fill" ${at}/>`;
    if (status === "contested")
      return `<circle class="mark-line" ${at}/><path class="mark-half" d="M${x} ${y - r}a${r} ${r} 0 0 1 0 ${2 * r}z"/>`;
    if (status === "stale")
      return `<circle class="mark-line" ${at}/><path class="mark-stroke" d="M${x - r * 0.7} ${+y + r * 0.7}L${+x + r * 0.7} ${y - r * 0.7}"/>`;
    return `<circle class="mark-line" ${at}/>`;
  }
  function statusMark(status) {
    return `<svg class="status-mark ${known(status)}" viewBox="-9 -9 18 18" aria-hidden="true">${markShape(known(status))}</svg>`;
  }

  /* A small map of the three lanes with one corner marked. */
  function laneMark(lane) {
    if (!LANES[lane]) return "";
    const [x, y] = { primary: [10, 3.5], independent: [3, 15.5], counter: [17, 15.5] }[lane];
    return `<svg class="lane-mark" viewBox="0 0 20 19" aria-hidden="true"><path d="M10 3.5L17 15.5H3Z"/><circle cx="${x}" cy="${y}" r="2.9"/></svg>`;
  }
  /* A whole report at a glance, drawn from its own lanes and sightings. */
  function thumb(map, kind = "") {
    if (!map)
      return `<svg class="map-thumb blank ${kind}" viewBox="0 0 ${WIDTH} ${HEIGHT}" aria-hidden="true"><path class="frame" d="${outline(1)}"/></svg>`;
    const sources = map.lanes.map((lane, i) => ({ lane, source_id: String(i) }));
    const claims = map.claims.map(([status, supports, weakens]) => ({
      status,
      evidence: [
        ...supports.map((n) => ({ source_id: String(n), stance: "supports" })),
        ...weakens.map((n) => ({ source_id: String(n), stance: "weakens" })),
      ],
    }));
    const { at, points } = layout(sources, claims);
    let lines = "",
      marks = "";
    claims.forEach((claim, i) => {
      if (!points[i]) return;
      const [x, y] = points[i].map((n) => n.toFixed(0));
      for (const e of claim.evidence) {
        const from = at.get(e.source_id);
        lines += `<path class="sight ${e.stance}" d="M${from[0].toFixed(0)} ${from[1].toFixed(0)}L${x} ${y}"/>`;
      }
      marks += `<g class="${known(claim.status)}">${markShape(known(claim.status), +x, +y, 22)}</g>`;
    });
    return `<svg class="map-thumb" viewBox="0 0 ${WIDTH} ${HEIGHT}" aria-hidden="true"><path class="frame" d="${outline(1)}"/>${lines}${marks}</svg>`;
  }
  /* The triangle, or a smaller copy of it around the centre. */
  function outline(scale) {
    const [a, b, c] = ORDER.map((lane) =>
      mix(CENTER, LANES[lane].corner, scale)
        .map((n) => n.toFixed(1))
        .join(" "),
    );
    return `M${a}L${b}L${c}Z`;
  }

  function sourcePositions(sources) {
    const lanes = { primary: [], independent: [], counter: [] };
    const labelled = sources.some((s) => LANES[s.lane]);
    sources.forEach((source, index) => {
      const lane = LANES[source.lane]
        ? source.lane
        : ORDER[Math.floor((index * 3) / Math.max(sources.length, 1))];
      lanes[lane].push(idOf(source, index));
    });
    const at = new Map();
    ORDER.forEach((lane, n) => {
      const corner = LANES[lane].corner;
      const before = mix(corner, LANES[ORDER[(n + 2) % 3]].corner, 0.5);
      const after = mix(corner, LANES[ORDER[(n + 1) % 3]].corner, 0.5);
      const reach = distance(corner, before) + distance(corner, after);
      const ids = lanes[lane];
      const gap = Math.min(34, (reach * 0.88) / Math.max(ids.length, 1));
      ids.forEach((id, i) => {
        const along = (i - (ids.length - 1) / 2) * gap;
        const side = along < 0 ? before : after;
        at.set(id, mix(corner, side, Math.abs(along) / distance(corner, side)));
      });
    });
    return { at, labelled, counts: ORDER.map((lane) => lanes[lane].length) };
  }

  function inside(point) {
    // Keep marks clear of the edges by pulling them toward the centre.
    const [a, b, c] = ORDER.map((lane) => LANES[lane].corner);
    const area = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1]);
    const u = ((b[1] - c[1]) * (point[0] - c[0]) + (c[0] - b[0]) * (point[1] - c[1])) / area;
    const v = ((c[1] - a[1]) * (point[0] - c[0]) + (a[0] - c[0]) * (point[1] - c[1])) / area;
    const least = Math.min(u, v, 1 - u - v);
    return least >= 0.09 ? point : mix(point, CENTER, Math.min(1, (0.09 - least) / (1 / 3 - least)));
  }

  function claimPositions(claims, at) {
    const points = claims.map((claim, index) => {
      const seen = [...new Set(bearing(claim).map((e) => e.source_id))]
        .map((id) => at.get(id))
        .filter(Boolean);
      if (!seen.length) return null;
      const mean = seen
        .reduce((sum, p) => [sum[0] + p[0], sum[1] + p[1]], [0, 0])
        .map((value) => value / seen.length);
      // One sighting cannot fix a point: it stays near its only source.
      const pulled = mix(mean, CENTER, seen.length === 1 ? 0.3 : 0.12);
      return inside([pulled[0] + (index % 3) - 1, pulled[1] + (index % 2)]);
    });
    for (let round = 0; round < 80; round++)
      for (let i = 0; i < points.length; i++)
        for (let j = i + 1; j < points.length; j++) {
          if (!points[i] || !points[j]) continue;
          const apart = distance(points[i], points[j]) || 0.01;
          if (apart >= 34) continue;
          const push = (34 - apart) / 2 / apart;
          const dx = (points[i][0] - points[j][0] || 0.5) * push,
            dy = (points[i][1] - points[j][1] || 0.3) * push;
          points[i] = inside([points[i][0] + dx, points[i][1] + dy]);
          points[j] = inside([points[j][0] - dx, points[j][1] - dy]);
        }
    return points;
  }

  function layout(sources, claims) {
    const placed = sourcePositions(sources);
    return { ...placed, points: claimPositions(claims, placed.at) };
  }

  function describe(sources, claims) {
    const count = (status) => claims.filter((c) => known(c.status) === status).length;
    return `${sources.length} sources and ${claims.length} claims: ${Object.keys(STATUS)
      .filter(count)
      .map((status) => `${count(status)} ${STATUS[status].toLowerCase()}`)
      .join(", ") || "none checked yet"}.`;
  }

  function svg(sources, claims, { interactive = true, animate = false } = {}) {
    const { at, labelled, counts, points } = layout(sources, claims);
    const used = new Set(claims.flatMap((c) => bearing(c).map((e) => e.source_id)));
    const lines = [],
      marks = [];
    claims.forEach((claim, index) => {
      const point = points[index];
      if (!point) return;
      const [x, y] = point.map((n) => n.toFixed(1));
      for (const e of bearing(claim)) {
        const from = at.get(e.source_id);
        if (from)
          lines.push(
            `<path class="sight ${e.stance === "weakens" ? "weakens" : "supports"}" data-claim="${index}" data-source="${esc(e.source_id)}" d="M${from[0].toFixed(1)} ${from[1].toFixed(1)}L${x} ${y}" pathLength="1"/>`,
          );
      }
      const status = known(claim.status);
      marks.push(
        `<g class="claim-point ${status}" data-claim="${index}"${interactive ? ` role="button" tabindex="0" aria-label="${esc(`${STATUS[status]}: ${claim.claim}`)}"` : ""}><circle class="hit" cx="${x}" cy="${y}" r="16"/><circle class="halo" cx="${x}" cy="${y}" r="12"/>${markShape(status, x, y, 7.5)}</g>`,
      );
    });
    const stations = sources
      .map((s, index) => {
        const p = at.get(idOf(s, index));
        const [x, y] = p.map((n) => Number(n.toFixed(1)));
        const cited = used.has(s.source_id);
        const out = mix(CENTER, p, 1 + 21 / distance(CENTER, p));
        return `<g class="station${cited ? " used" : ""}" data-source="${esc(s.source_id)}" data-index="${index}">${interactive ? `<circle class="hit" cx="${x}" cy="${y}" r="13"/>` : `<title>${esc(s.title)}</title>`}<circle class="dot" cx="${x}" cy="${y}" r="${cited ? 5 : 4}"/>${cited ? `<text x="${out[0].toFixed(1)}" y="${(out[1] + 5).toFixed(1)}" text-anchor="middle">${index + 1}</text>` : ""}</g>`;
      })
      .join("");
    const labels = ORDER.map((lane, n) => {
      const [x, y, anchor] = LANES[lane].text;
      return `<text class="lane-name" x="${x}" y="${y}" text-anchor="${anchor}">${LANES[lane].label}${counts[n] ? ` <tspan>${counts[n]}</tspan>` : ""}</text>`;
    }).join("");
    return `<svg class="evidence-map${animate ? " animate" : ""}" viewBox="0 0 ${WIDTH} ${HEIGHT}" role="${interactive ? "group" : "img"}" aria-label="Evidence map. ${esc(describe(sources, claims))}"><path class="frame" d="${outline(1)}"/><path class="sweep" d="${outline(1)}" pathLength="1"/>${[0.66, 0.33].map((scale) => `<path class="band" d="${outline(scale)}"/>`).join("")}${lines.join("")}${stations}${labelled || !sources.length ? labels : ""}${marks.join("")}</svg>`;
  }

  function mount(host, sources, claims, options = {}) {
    host.innerHTML =
      svg(sources, claims, options) +
      (options.interactive === false
        ? ""
        : '<p class="map-reading"></p>');
    const drawing = host.querySelector("svg"),
      reading = host.querySelector(".map-reading");
    const resting = options.caption || "Choose a claim or a source to see what connects them.";
    if (!reading) return { select() {} };
    let selected = null;
    function show(index) {
      const claim = claims[index];
      drawing.classList.toggle("focused", Boolean(claim));
      const ids = new Set(bearing(claim).map((e) => e.source_id));
      drawing
        .querySelectorAll("[data-claim]")
        .forEach((n) => n.classList.toggle("on", Number(n.dataset.claim) === index));
      drawing
        .querySelectorAll(".station")
        .forEach((n) => n.classList.toggle("on", ids.has(n.dataset.source)));
      reading.innerHTML = claim
        ? `${statusMark(claim.status)}<span>${esc(claim.claim)}</span>`
        : esc(resting);
    }
    /* A source lights every claim it bears on, for or against. */
    function showSource(index) {
      const id = sources[index].source_id;
      const met = new Set(
        claims.flatMap((claim, n) => (id && bearing(claim).some((e) => e.source_id === id) ? [n] : [])),
      );
      drawing.classList.add("focused");
      drawing.querySelectorAll(".claim-point").forEach((n) =>
        n.classList.toggle("on", met.has(Number(n.dataset.claim))),
      );
      drawing.querySelectorAll(".sight").forEach((n) => n.classList.toggle("on", n.dataset.source === id));
      drawing.querySelectorAll(".station").forEach((n) =>
        n.classList.toggle("on", Number(n.dataset.index) === index),
      );
      reading.innerHTML = `<b>${index + 1}</b><span>${esc(sources[index].title || "Untitled source")}<small>${met.size ? `Bears on ${met.size} claim${met.size === 1 ? "" : "s"}` : "Read, but no claim rests on it"}</small></span>`;
    }
    const station = (event) => event.target.closest(".station");
    drawing.addEventListener("pointerover", (event) => {
      if (station(event)) showSource(Number(station(event).dataset.index));
      else if (!event.target.closest(".claim-point")) show(selected);
    });
    drawing.addEventListener("click", (event) => {
      if (station(event)) options.onSource?.(Number(station(event).dataset.index));
    });
    const at = (event) => {
      const node = event.target.closest(".claim-point");
      return node ? Number(node.dataset.claim) : null;
    };
    drawing.addEventListener("pointerover", (event) => at(event) !== null && show(at(event)));
    drawing.addEventListener("pointerleave", () => show(selected));
    drawing.addEventListener("focusin", (event) => at(event) !== null && show(at(event)));
    drawing.addEventListener("focusout", () => show(selected));
    const choose = (index) => {
      selected = index;
      show(index);
      options.onSelect?.(index);
    };
    drawing.addEventListener("click", (event) => at(event) !== null && choose(at(event)));
    drawing.addEventListener("keydown", (event) => {
      if (!["Enter", " "].includes(event.key) || at(event) === null) return;
      event.preventDefault();
      choose(at(event));
    });
    show(null);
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
