# Roadmap

Where the work stands. Update this file with every change that finishes or opens an item.

## Now: 1.0.0

The version stays here until the owner approves a new one. Finished work is added to this list.

- **Research.** A loop that returns to search for open questions and reads public full text. A second reading judges every passage, and a separate check compares report sentences with their sources when available. The method page lists changes.
- **Originals and neighbours.** A web page that retells a study leads to the study itself. Reference lists and later citations of the chosen papers are searched, and claims that carry the answer on one independent source are searched for again. Retracted work is left out, from every index.
- **Landmark studies.** The reference lists of all reviews found are read together, so that the studies a field rests on reach the model. `scripts/coverage.py` measures this on six questions with known landmark studies, without a model.
- **Tables.** Figures that papers and official pages give only in tables are read with their headings.
- **Certainty.** Each finding gets a level by GRADE's criteria, set by code from concerns a model must give reasons for. Sources that share data are marked and count once, also when two papers follow the same cohort or a page only probably retells a study.
- **Questions of fact.** A question one or two documents settle gets three searches and a short answer. Deep research is never shortened.
- **What was left out.** Each search step lists the papers that were passed over, with the reason.
- **Continuing.** An investigation stopped by a restart, a time limit or a provider goes on from its last finished step.
- **Quality set.** `scripts/quality.py` asks a real model five questions with known answers and checks the reports by code.
- **Follow-up questions.** Ask about a finished report. The answer comes from its sources, opened again, and is checked like the report.
- **Your own documents.** PDF, text and Markdown files take part in an investigation beside what the search finds.
- **Current events.** Web searches go to official sites as well as the open web, and pages carry their publication date. PDFs on the web are read, and named by the title they carry.
- **Sources.** Search keeps to each index's pace. When one does not answer, others fill in and the report says which was missing.
- **Models.** A Claude or ChatGPT plan through Claude Code or Codex on the same computer, API keys for six providers, or a local server. What is ready connects by itself, and every model is named by its exact version.
- **Reading and writing.** Each model chooses its papers, reads their methods and results, records how each study was done and revises its own draft. Small or metered models do this in short steps; capable ones read papers nearly whole and write longer, argued reviews.
- **Interface.** One question field, an editable plan, an evidence map that ranks claims by certainty, passage previews, notes, quick search and a library, in light and dark. Follows Apple's Human Interface Guidelines: floating glass controls, grouped settings, one bar while reading, and a tab bar and sheets on phones.
- **Output.** Reports in English and Indonesian; Markdown, PDF and BibTeX built from source records.

Known limits: the model decides whether a passage or sentence holds up, so results vary between runs and a loose summary can still pass. A "supported" mark still deserves a look at its passage. Small models can still mistake a study's comparison group, for example calling a normal diet "calorie restriction". They can also present one study as its own confirmation when the study a question names was not found. A capable model is the better choice when the answer matters.

## Next

- **Tell a cited trial from a pooled one.** A trial that a review cites counts as part of it. That is not always so, and errs toward fewer independent sources.
- **Widen the quality set.** Five questions about invented places show whether the rules of evidence hold. `scripts/coverage.py` measures search on real literatures; what is still missing is a measure of how well the finished report uses them.

A side-by-side comparison with other research tools was considered and dropped by the owner.

## The foundation, reviewed on 2026-12-30

Decisions of the first versions were judged again by code, by the stored runs and by measurement.

- **Kept.** FastAPI, SQLite, the plain interface and the five-step loop with separate checking. LangGraph does little here, but replacing it would not improve a report.
- **Replaced.** Tables were thrown away. Results were offered in turn instead of by merit. Every depth stopped at 20 sources.
- **Removed.** The Streamlit client, its requirements and unused code.
- **Open.** The plan is written before any literature is seen.

## Later

- Claude Code cannot list its models, so new Claude versions are added by hand in `subscription.py`.
- Notes stored with the library, so they are not tied to one browser.
- Follow-up questions that search for new sources when the report's own do not answer.
- Scanned documents, which hold no text to read.
- A library longer than the latest 100 investigations.

## Never checked

OAuth sign-in with real accounts, research with a paid Claude, OpenAI, Gemini, DeepSeek or OpenRouter key, a local model, a full accessibility audit, a load test, a run on macOS, a local container build.

## Before any public, multi-user release

Accounts and ownership of every job, durable jobs and events across workers, quotas per person, managed secrets, versioned database migrations, monitored backups and a security test of page fetching.
