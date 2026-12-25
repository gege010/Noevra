const { test } = require("node:test");
const assert = require("node:assert/strict");
const { layout, svg, thumb } = require("../src/static/evidence-map.js");

const lanes = ["primary", "independent", "counter"];
const sources = Array.from({ length: 30 }, (_, i) => ({
  source_id: `S-${i + 1}`,
  title: `Source ${i + 1}`,
  lane: lanes[i % 3],
}));
const claim = (ids, status = "supported") => ({
  claim: "A claim",
  status,
  evidence: ids.map((id) => ({ source_id: id, stance: "supports" })),
});
const center = [320, 346];
const away = (p) => Math.hypot(p[0] - center[0], p[1] - center[1]);

test("a claim seen from every lane sits nearer the middle than one with a single source", () => {
  const { points } = layout(sources, [claim(["S-1", "S-2", "S-3"]), claim(["S-1"])]);
  assert.ok(away(points[0]) < away(points[1]));
});

test("claims never overlap and stay inside the triangle", () => {
  const { points } = layout(sources, Array.from({ length: 14 }, () => claim(["S-1", "S-2"])));
  points.forEach((p, i) => {
    assert.ok(p[1] > 52 && p[1] < 498);
    points.slice(i + 1).forEach((q) => assert.ok(Math.hypot(p[0] - q[0], p[1] - q[1]) > 20));
  });
});

test("claims without a matched source are not drawn as if they had one", () => {
  assert.equal(layout(sources, [claim([])]).points[0], null);
  assert.ok(!svg(sources, [claim([], "unverified")]).includes("claim-point"));
});

test("source and claim text cannot inject markup into the map", () => {
  const html = svg(
    [{ source_id: "S-1", title: "<img src=x>", lane: "primary" }],
    [{ ...claim(["S-1"]), claim: '"><script>x</script>' }],
  );
  assert.ok(!html.includes("<img") && !html.includes("<script>"));
});

test("a passage that does not settle a claim is not drawn as a sightline", () => {
  const drawn = svg(sources, [
    { claim: "x", status: "supported", evidence: [
      { source_id: "S-1", stance: "supports" }, { source_id: "S-2", stance: "neutral" } ] },
  ]);
  assert.equal(drawn.match(/class="sight/g).length, 1);
});

test("a library map draws one mark per located claim and stays empty without a report", () => {
  const drawn = thumb({ lanes, claims: [["supported", [0, 1], []], ["contested", [0], [2]], ["unverified", [], []]] });
  assert.equal(drawn.match(/class="sight/g).length, 4);
  assert.equal(drawn.match(/<g class=/g).length, 2);
  assert.ok(thumb(null, "stopped").includes("blank stopped"));
  assert.ok(!thumb(null).includes("sight"));
});

test("every status is drawn with a valid path, wherever the claim lands", () => {
  for (const status of ["supported", "contested", "unverified", "stale"]) {
    const drawn = svg(sources, [claim(["S-1", "S-2"], status)]);
    for (const [, d] of drawn.matchAll(/ d="([^"]*)"/g)) assert.ok(!/\d\.\d+\.\d/.test(d), d);
  }
});
