"""Academic Writer agent node — synthesizes publication-grade research monographs."""

from __future__ import annotations
import json
import re
import structlog
from langchain_core.messages import SystemMessage, HumanMessage
from src.agents.evidence import UNTRUSTED_DATA
from src.agents.state import AgentState
from src.agents.llm_factory import create_llm

logger = structlog.get_logger()

WRITER_SYSTEM = """You are a Distinguished Academic Fellow and Senior Scientific Editor.
Your objective is to author an authoritative, publication-ready Academic Research Monograph based STRICTLY on verified empirical evidence and retrieved literature.

Academic Tone and Stylistic Guidelines:
1. **Conservative, Rigorous, and Educational:**
   - Avoid sensationalist buzzwords, hyperbole, and speculative puffery.
   - Employ measured, exact academic terminology (e.g., "empirical data suggests", "statistically significant correlation", "methodological constraints demonstrate").
   - Balance scholarly depth with didactic clarity so that a domain researcher or technical executive can digest complex nuances.
2. **Zero Hallucination & Dense Inline Citation:**
   - Anchor every scientific assertion, benchmark, or historical claim to specific sources using bracketed numeric markers `[1]`, `[2]` even for author-year styles. Use separate markers for each source.
   - Never invent paper titles, authors, or data points not present in the provided evidence.
3. **Structured Academic Architecture:**
   - **# Title** (Scholarly, precise, non-clickbait)
   - **## Abstract** (Structured: Background, Objectives, Corpus & Methodology, Key Empirical Findings, Epistemic Implications)
   - **## 1. Introduction & Contextual Background**
   - **## 2. Theoretical Framework & Methodological Taxonomy**
   - **## 3. Systematic Literature Review & Evidence Synthesis** (Deep narrative with dense inline citations)
   - **## 4. Quantitative Synthesis & Comparative Benchmark Table** (Must include at least one detailed Markdown table comparing methodologies, metrics, or performance)
   - **## 5. Critical Analysis, Contradictions, & Methodological Limitations**
   - **## 6. Strategic Implications & Future Research Horizons**
   - End before references. The application appends the bibliography. Cite both sides of every contested finding. Never present stale or unverified claims as facts.
4. **Language:**
   - Write in the requested language (English or Bahasa Indonesia) maintaining uncompromising academic formality throughout."""


async def writer_node(state: AgentState) -> dict:
    """Synthesize verified sources and evidence matrix into an academic research paper."""
    query = state.get("query")
    depth = state.get("depth", "standard")
    language = state.get("language", "en")
    citation_style = state.get("citation_style", "ieee")
    sources = state.get("sources", [])
    evidence_matrix = state.get("evidence_matrix", [])
    verification_report = state.get("verification_report", {})

    # Build reference mapping
    ref_list = []
    for s in sources:
        authors = s.get("authors", [])
        author_str = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")
        if not author_str:
            author_str = "Anonymous / Institutional Author"
        year = s.get("published_date", "") or "n.d."
        doi = s.get("doi", "")
        url = s.get("url", "")
        journal = s.get("journal") or s.get("source_type", "Research Publication")
        ref_list.append(
            f'{author_str} ({year}). "{s.get("title")}". {journal}. {f"DOI: {doi}" if doi else f"URL: {url}"}'
        )

    ref_list = [re.sub(r"([\\`*{}\[\]<>|])", r"\\\1", " ".join(ref.split())) for ref in ref_list]
    ref_list = [f"[{i}] {ref}" for i, ref in enumerate(ref_list, 1)]
    formatted_refs = "\n".join(ref_list)

    # Word count expectations based on depth
    word_target = (
        "1,200 - 1,800 words"
        if depth == "quick"
        else ("4,000 - 6,500 words" if depth == "deep" else "2,500 - 4,000 words")
    )

    contract = state.get("contract", {})
    # Build compact token-efficient ledger representation to avoid provider TPM exhaustion
    numbers = {source.get("source_id"): i for i, source in enumerate(sources, 1)}
    compact_ledger = []
    for e in evidence_matrix:
        ev_items = e.get("evidence", [])
        passages = (
            [
                {
                    "source": numbers.get(ev.get("source_id")),
                    "stance": ev.get("stance"),
                    "quote": ev.get("passage", "")[:600],
                }
                for ev in ev_items
                if ev.get("stance") in ("supports", "weakens") and ev.get("source_id") in numbers
            ]
            if e.get("status") in ("supported", "contested")
            else []
        )
        compact_ledger.append(
            {
                "claim_id": e.get("claim_id"),
                "claim": e.get("claim"),
                "status": e.get("status", "unverified"),
                "passages": passages,
                "source_indices": e.get("supporting_source_indices", []),
                "author_year": e.get("primary_author_year"),
                "open_question": e.get("open_question", ""),
            }
        )

    prompt = f"""Topic: "{query}"
Depth Level: {depth.upper()} (Target Length: {word_target})
Citation Style: {citation_style.upper()}
Language: {"Indonesian (Formal Academic)" if language == "id" else "English (Formal Academic)"}

RESEARCH CONTRACT:
{json.dumps(contract, indent=2)}

---
VERIFIED EVIDENCE LEDGER (Center of Truth — Write ONLY what this ledger supports):
{json.dumps(compact_ledger, ensure_ascii=False)}

---
AUDIT VERDICT & CONTRADICTIONS:
{json.dumps(verification_report, indent=2)}

---
BIBLIOGRAPHIC REPOSITORY ({len(sources)} retrieved source records; metadata is not claim verification):
{formatted_refs}

Authoring Directives (Research Machine Specification):
1. Include the Research Contract blockquote directly after the Title and before the Abstract.
2. In Section 3 (Evidence Synthesis), cite claims using bracketed numbers `[N]` directly corresponding to the Bibliographic Repository.
3. In Section 4, generate an informative Markdown Comparative Benchmark Table comparing key methodologies, empirical metrics, and findings.
4. In Section 5 (Critical Analysis, Contradictions & Limitations):
   - Explicitly detail any contested evidence or methodological divergences identified in the Evidence Ledger.
   - Do NOT silently average conflicting sources: explain where their experimental setups, sample distributions, or assumptions disagree.
5. In Section 6, explicitly list open questions and what the published evidence DOES NOT settle.
6. Ensure tone is educational, conservative, rigorous, and fully grounded."""

    available = [ev for row in compact_ledger for ev in row["passages"]]
    allowed = {ev["source"] for ev in available}
    required = {
        ev["source"]
        for row in compact_ledger
        if row["status"] == "contested"
        for ev in row["passages"]
    }
    draft = ""
    if allowed or not verification_report:
        try:
            draft = await compose(state, prompt)
        except RuntimeError:
            if not available:
                raise
            # Keep matched passages when synthesis times out or is rate limited.
            draft = ""
    draft = re.split(
        r"(?im)^#{1,6}\s*(?:7\.?\s*)?(?:references|daftar pustaka|bibliography)\s*$", draft
    )[0].strip()
    cited = {int(n) for n in re.findall(r"\[([0-9]{1,6})\]", draft)}
    fallback = (
        not cited
        or not cited <= allowed
        or not required <= cited
        or bool(re.search(r"\[\s*\d+(?:\s*[,–-]|\d{6})", draft))
    )
    if fallback:
        draft = (
            "# Bukti terbatas\n\nSintesis belum terverifikasi. Perlu pemeriksaan manual."
            if language == "id"
            else "# Limited evidence\n\nSynthesis unverified. Human review required."
        )
        cited = set()
        for row in compact_ledger:
            if not row["passages"]:
                continue
            draft += "\n\n## " + row["claim_id"] + " (" + row["status"] + ")"
            for ev in row["passages"]:
                quote = re.sub(r"([^\w\s])", r"\\\1", " ".join(ev["quote"].split()))
                draft += f"\n\n> {ev['stance']} [{ev['source']}] — {quote}"
                cited.add(ev["source"])
    if cited:
        draft += "\n\n## " + ("Daftar pustaka" if language == "id" else "References")
        draft += "\n\n" + "\n\n".join(ref_list[i - 1] for i in sorted(cited))

    step_log = {
        "node": "writer",
        "title": "Evidence only" if fallback else "Scholarly Monograph Composed",
        "detail": "Insufficient evidence or invalid citations. Human review required."
        if fallback
        else f"Generated academic monograph ({len(draft.split())} words) with comparative evidence table and citations.",
        "word_count": len(draft.split()),
        "citations_indexed": len(cited),
        "evidence_only": fallback,
    }

    logger.info("writer_completed", job_id=state.get("job_id"), words=len(draft.split()))
    return {
        "draft": draft,
        "status": "reviewing",
        "step_logs": state.get("step_logs", []) + [step_log],
    }


async def compose(state, prompt):
    llm = create_llm(
        provider=state.get("provider"),
        model=state.get("model"),
        api_key=state.get("api_key"),
        auth_type=state.get("auth_type", "api_key"),
        base_url=state.get("base_url"),
        temperature=0.15,
    )

    messages = [
        SystemMessage(content=WRITER_SYSTEM + UNTRUSTED_DATA),
        HumanMessage(content=prompt),
    ]

    try:
        response = await llm.ainvoke(messages)
        metadata = response.response_metadata or {}
        if (
            metadata.get("finish_reason") in ("length", "MAX_TOKENS")
            or metadata.get("stop_reason") == "max_tokens"
        ):
            raise RuntimeError("The provider truncated the report before completion.")
        content = response.content
        if isinstance(content, list):
            draft = " ".join(
                [c.get("text", "") if isinstance(c, dict) else str(c) for c in content]
            )
        else:
            draft = str(content)
    except Exception as exc:
        logger.error("writer_invocation_failed", error_type=type(exc).__name__)
        raise RuntimeError("The writing provider did not complete the report.") from None
    if not draft.strip():
        raise RuntimeError("The writing provider returned an empty report.")

    return draft
