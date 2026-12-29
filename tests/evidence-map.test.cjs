const { test } = require("node:test");
const assert = require("node:assert/strict");
const { layout, svg, thumb } = require("../src/static/evidence-map.js");

const sources = Array.from({ length: 30 }, (_, i) => ({ source_id: `S-${i + 1}`, title: `Source ${i + 1}` }));
const claim = (ids, status = "supported", level = null, question = 1) => ({
  claim: "A claim",
  status,
  question,
  certainty: level && { level },
  evidence: ids.map((id) => ({ source_id: id, stance: "supports" })),
});
const bandOf = (place, i) =>
  place.bands.find((b) => place.points[i][1] > b.y && place.points[i][1] < b.y + b.height).label;

test("a surer claim stands higher, and an unrated one is never given a level", () => {
  const place = layout(sources, [
    claim(["S-1"], "supported", "very low"),
    claim(["S-1"], "supported", "high"),
    claim(["S-1", "S-2", "S-3"]),
  ]);
  assert.ok(place.points[1][1] < place.points[0][1]);
  assert.deepEqual([0, 1, 2].map((i) => bandOf(place, i)), ["Very low certainty", "High certainty", "Not rated"]);
});

test("without ratings claims stand by their independent sources", () => {
  const shared = { ...claim(["S-1", "S-2", "S-3"]), independent: 1 };
  const place = layout(sources, [claim(["S-1", "S-2", "S-3"]), claim(["S-1"]), shared, claim([], "unverified")]);
  assert.deepEqual(
    [0, 1, 2, 3].map((i) => bandOf(place, i)),
    ["Three or more sources", "One source", "One source", "No confirmed passage"],
  );
});

test("points never overlap and stay inside the drawing at every width", () => {
  const many = Array.from({ length: 60 }, (_, i) => claim(["S-1"], "supported", "low", 1 + (i % 5)));
  for (const width of [240, 320, 476, 640]) {
    const { points, height, columns } = layout(sources, many, { width, questions: ["a", "b", "c", "d", "e"] });
    assert.equal(columns.length, width >= 400 ? 5 : 0);
    points.forEach((p, i) => {
      assert.ok(p[0] >= 12 && p[0] <= width - 12 && p[1] < height);
      points.slice(i + 1).forEach((q) => assert.ok(Math.hypot(p[0] - q[0], p[1] - q[1]) >= 23.9));
    });
  }
});

test("claims outside every sub-question get a column of their own", () => {
  const { columns, points } = layout(sources, [claim(["S-1"], "supported", "low", 0), claim(["S-1"], "supported", "low", 1)], {
    questions: ["a", "b"],
  });
  assert.equal(columns.at(-1).text, "Other claims");
  assert.ok(points[0][0] > points[1][0]);
});

test("source, question and claim text cannot inject markup into the map", () => {
  const html = svg(
    [{ source_id: "S-1", title: '"><img src=x>' }],
    [{ ...claim(["S-1"]), claim: '"><script>x</script>' }],
    { questions: ["<b>one</b>", "two"] },
  );
  assert.ok(!html.includes("<img") && !html.includes("<script>") && !html.includes("<b>"));
});

test("a source counts as used only when a passage settles something", () => {
  const drawn = svg(sources, [
    { claim: "x", status: "supported", evidence: [
      { source_id: "S-1", stance: "supports" }, { source_id: "S-2", stance: "neutral" } ] },
  ]);
  assert.equal(drawn.match(/class="station used"/g).length, 1);
});

test("a library map shows the levels that hold claims and stays empty without a report", () => {
  const drawn = thumb({ claims: [["supported", "high", 2], ["contested", "low", 1], ["supported", "low", 1]] });
  assert.equal(drawn.match(/class="supported"/g).length, 2);
  assert.equal(drawn.match(/class="contested"/g).length, 1);
  assert.ok(thumb(null, "stopped").includes("blank stopped"));
  assert.ok(!thumb(null).includes("supported"));
});
