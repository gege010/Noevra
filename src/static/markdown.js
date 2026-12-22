/* Reports are model output about retrieved pages: raw HTML is escaped, link schemes are
   limited and images are never fetched. */
(function (root) {
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
function safeUrl(value) {
  try {
    const url = new URL(String(value));
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}
// Retrieved content stays data: raw HTML is escaped and URL schemes are constrained.
function markdownEngine() {
  const factory =
    typeof module !== "undefined" && module.exports
      ? require("./vendor/markdown-it/markdown-it.min.js")
      : root.markdownit;
  const md = factory({
    html: false,
    linkify: false,
    typographer: false,
    breaks: false,
  });
  const textRule = md.renderer.rules.text;
  md.renderer.rules.text = (tokens, index, options, env, self) => {
    const text = textRule(tokens, index, options, env, self);
    return text.replace(
      /\[(\d+)\]/g,
      (_, n) =>
        `<button class="citation" data-citation="${Number(n)}" aria-label="Inspect source ${Number(n)}" type="button">${Number(n)}</button>`,
    );
  };
  md.renderer.rules.link_open = (tokens, index, options, env, self) => {
    tokens[index].attrSet("target", "_blank");
    tokens[index].attrSet("rel", "noopener noreferrer");
    return self.renderToken(tokens, index, options);
  };
  // Preserve TeX delimiters and escapes for the local math renderer.
  md.inline.ruler.before("escape", "math_passthrough", (parser, silent) => {
    const start = parser.pos;
    const rest = parser.src.slice(start);
    let end = -1;
    if (rest.startsWith("\\(")) {
      const close = parser.src.indexOf("\\)", start + 2);
      if (close >= 0) end = close + 2;
    } else if (rest.startsWith("\\[")) {
      const close = parser.src.indexOf("\\]", start + 2);
      if (close >= 0) end = close + 2;
    } else if (rest.startsWith("$")) {
      const length = rest.startsWith("$$") ? 2 : 1;
      const close = parser.src.indexOf("$".repeat(length), start + length);
      if (close >= 0) end = close + length;
    }
    if (end < 0) return false;
    if (!silent) {
      const token = parser.push("text", "", 0);
      token.content = parser.src.slice(start, end);
    }
    parser.pos = end;
    return true;
  });
  md.renderer.rules.table_open = () =>
    '<div class="table-wrap" tabindex="0" role="region" aria-label="Research comparison table"><table>';
  md.renderer.rules.table_close = () => "</table></div>";
  md.renderer.rules.image = (tokens, index) => esc(tokens[index].content);
  return md;
}
function inlineMarkdown(value) {
  return markdownEngine().renderInline(String(value || ""));
}
function renderMarkdown(markdown) {
  const md = markdownEngine(),
    toc = [],
    env = {};
  const tokens = md.parse(String(markdown || ""), env);
  let index = 0;
  tokens.forEach((token, i) => {
    if (token.type === "heading_open") {
      const id = `section-${++index}`;
      token.attrSet("id", id);
      if (token.tag === "h2")
        toc.push({ id, text: tokens[i + 1]?.content || "" });
    }
  });
  return { html: md.renderer.render(tokens, md.options, env), toc };
}
  const api = { esc, safeUrl, inlineMarkdown, renderMarkdown };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.NoevraMarkdown = api;
})(typeof window === "undefined" ? {} : window);
