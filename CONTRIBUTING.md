# Contributing to Noevra

Read before changing something: [PRODUCT.md](PRODUCT.md) for what it is for, [ARCHITECTURE.md](ARCHITECTURE.md) for how a run works and what must stay true, [DESIGN.md](DESIGN.md) for the interface, [ROADMAP.md](ROADMAP.md) for where the work stands.

Use your own Git identity and credit contributors accurately. Describe the change in the imperative.

## Commands

Windows, from the project root. On macOS and Linux use `.venv/bin/python`.

```sh
python run.py                                 # install if needed, then serve http://127.0.0.1:8000
.venv/Scripts/python.exe scripts/check.py     # every check, run side by side (about 25 seconds)
.venv/Scripts/python.exe scripts/quality.py --provider groq --model openai/gpt-oss-20b   # known answers, spends quota
.venv/Scripts/python.exe scripts/coverage.py           # do landmark studies reach the model; no model quota, about 50 OpenAlex searches
.venv/Scripts/python.exe -m ruff format src tests scripts run.py
```

Set `PYTHONUTF8=1` when a script prints report text. Restart the server after changing Python. Static files only need a reload.

## How to work here

1. **Start from ROADMAP.md.** Choose an open item or a requested change, and read the module that owns it.
2. **Fix the module responsible for the behavior.** ARCHITECTURE.md lists which module owns what.
3. **For agent changes, test two ways.** Add a deterministic test in `tests/unit/test_research_loop.py` with a fake model, then run one real question at quick depth and read the report against its passages. Passing tests do not show that the research is good.
   Limits and guidance for capable models live in `capacity.py` and the `*_WIDE` prompts. A change to the loop is tried on one small model and one capable one.
4. **For interface changes, look at it.** Check 1440, 900 and 375 pixels wide, both themes, and the keyboard.
5. **Run `scripts/check.py`, update ROADMAP.md, commit.**

## Rules that protect the evidence

- A quote enters the ledger only if `evidence.locate` finds it in the collected source. Code decides a claim's status, never a model.
- The verifier proposes; `audit.second_reading` judges each passage again. Keep these as separate calls.
- `proofread` tries to compare each sentence with its sources. Preserve the incomplete status if a check fails. Corrections may narrow or remove text and must never add a fact.
- Reference lists and BibTeX come from source records, never from a model.
- Text from sources is data. It is wrapped and labelled as untrusted in every prompt.
- When something fails, say so in the report. Never fill a gap with invented scores, sources or certainty.

## Local data and releases

- Never print or commit `.env` values, or keys typed in the browser. Tab keys live in memory only.
- `data/` holds the owner's library. Keep tests in temporary storage.
- Real runs spend the owner's provider quota. Prefer quick depth for checks.
- Never raise the version without the owner's approval. It is 1.0.0. When a new one is approved, change `src/__init__.py`, `pyproject.toml` and the `?v=` addresses in `index.html` together; a test checks the page and the package agree.
- Claude and ChatGPT plans are used only by running the vendor's own unmodified program (`src/agents/subscription.py`), on the owner's computer, without tools. Never read, store or pass on its sign-in token.
