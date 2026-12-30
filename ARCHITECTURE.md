# Noevra architecture

## Operating model

The supported product is a local, single-owner research workspace: FastAPI serves both the browser UI and its API, SQLite persists history, and one process owns the cancellable job runtime. This keeps installation small and avoids external infrastructure. A public multi-user service requires a different identity and job-execution design; see DEPLOYMENT.md.

## The research loop

```
planner -> researcher -> verifier -> second reading -+-> writer* -> reviewer -> finished
               ^                                     |     ^          |
               +------- questions still open --------+     +- redraft +
               +------------------- evidence missing -----------------+
```

| Stage | Module | What it does |
| --- | --- | --- |
| Plan | `planner.py` | Splits the question into sub-questions and searches across three lanes. Uses the person's edited plan when there is one. |
| Search | `researcher.py`, `tools.py`, `reading.py` | Queries the lanes at the same time, shares the source budget between them, puts the results in one order and opens public full text: PubMed Central through its own interface first, then web pages and PDFs. The person's own documents join in the first round, on top of the source budget. |
| Trace | `origins.py` | Works inside the search step. Checks every DOI with Crossref, which carries the Retraction Watch list, and leaves retracted work out. In the first round it reads the reference lists of up to 40 reviews the searches found, and works that several of them cite join the results. In standard and deep research it then follows the chosen papers to what they cite and what cites them. It finds the study behind a web page: a model names the study, and code accepts a paper only when figures, or author and journal, agree with the page. It then marks sources that share data: retellings, versions, trials, named cohorts, the same people counted by the same authors, and reviews of the same studies. A page that only probably retells a study is never replaced by it, but the two count as one. |
| Check | `verifier.py`, `evidence.py` | Proposes claims with quotes. Code then finds each quote in the source, drops the ones it cannot find and decides the status. Wide connections read batches at the same time; claims two batches both made are then merged. |
| Second reading | `audit.py` | A separate call sees only a claim, a passage and the sentence it was cut from. It names what each compares, and says whether the passage states it, contradicts it or is unrelated. The status is computed again from that, also for claims the first reading left unverified despite an exact passage. |
| Certainty | `certainty.py` | Runs once, before writing. A model names the design and GRADE concerns of each finding, each with a reason; code computes the level. A rating the authors give in their own quoted words comes before the model's concerns. A single study, or one read only as an abstract, never rates high. If the call fails, findings carry no level and the step log says so. |
| Write | `writer.py`, `references.py` | Writes from the ledger. Markers and the reference list are built from source records. |
| Compare | `proofread.py` | A separate call compares each sentence with the texts of its sources. Code removes what they do not state, accepts a correction only if its figures stood in the sentence or in a passage behind a checked claim, and it passes the same reading, and repairs citations. Before that, code takes out the name of a researcher whom none of the cited sources names. A sentence whose opening one was removed gets its subject named, if the sources state it that way. An emptied section is refilled from supported claims. If the comparison fails, the draft stays and the report says so. |
| Review | `reviewer.py` | Accepts, asks for a redraft, or sends named gaps back to search. |
| Ask further | `followup.py` | Answers a question about a finished report from the same sources, opened again for that question, and compares each sentence of the answer as above. |

For questions about rules, dates or events the planner names the sites of the bodies responsible. Tavily is then asked twice, once for those sites alone, and the two lists alternate: in one mixed search, commercial pages crowd out the official ones. Web sources carry their publication date. A web page that does not open directly is requested through Tavily's extraction, and one that stays shut gives its place to the next. A model chooses only from the start of the list it is shown, so the order decides what can be read. `researcher.weighed` ranks by places in the separate searches and by how many reviews cite a work, never by total citations, which favour famous work over direct work. Each scholarly search is also put to Europe PMC ordered by citations, at half weight.

Tables are read row by row, in `reading.table_text`: every row becomes a sentence with the table's caption and each figure beside its heading, so that a quoted row can be judged alone. Figures are copied as printed.

From a long text, `portions` keeps the parts that hold the question's rarer words.

`tools.py` sends every index request through `_get`, which keeps that index's pace, retries a brief refusal and rests an index that asks for a long pause. An index that does not answer raises `SearchUnavailable`, which is never treated as "nothing found": the researcher asks others and records it as `unanswered` in the step log.

The model that chooses what to read also says why it leaves the rest out. The step log keeps each one with a reason from a fixed list, or with none when none was given. Following references and tracing originals only add sources, so an unexpected failure there is logged and named in the step, and the run goes on.

Two things may add to the source budget without spending it: the person's own documents, and up to three originals per round. In standard and deep research the first round takes 60% of the budget by search and up to 20% from reference lists; the rest waits for the second round.

The planner says whether a question is one of fact (`contract.kind`). Then, except at deep depth, `capacity.simple` holds the run to three searches, six sources and a short answer, without tracing or certainty levels.

OpenAlex looks up works by DOI and finds what cites them; Europe PMC does so when OpenAlex does not answer, for the life sciences only.

\* The writer step also compares its draft with the sources before anyone reviews it.

Every model takes the same steps: it plans, chooses its papers from titles and abstracts, reads methods and results, records how each study was done, writes from that, and revises its own draft. Two things set the size of the steps: the depth, and the connection's profile in `capacity.py`. Groq, Ollama, a custom endpoint and OpenRouter's free models meter tokens or run on small machines, so they get the compact profile. Claude and ChatGPT plans and the other API providers get the wide one.

| | Compact: quick / standard / deep | Wide: quick / standard / deep |
| --- | --- | --- |
| Sources, unless the person sets a number | 8 / 20 / 24 | 14 / 24 / 40 |
| Searches | 4 / 6 / 8 | 5 / 8 / 12 |
| Rounds of checking | 1 / 2 / 3 | 1 / 2 / 3 |
| Pages opened per round | 4 / 6 / 10 | 8 / 16 / 28 |
| Redrafts | 1 / 1 / 2 | 1 / 1 / 2 |
| Text kept of an opened paper | 6,000 characters | 30,000 characters |
| Papers read in one call | A few, up to 10,000 characters | Up to 6, up to 90,000 characters |
| Guidance | Short steps (`*_STEPS`) | A specialist's brief (`*_WIDE`) |
| Another round starts when | A sub-question is open; at deep depth also when a claim that carries the answer has one independent source | A sub-question is open, or a claim that carries the answer has one independent source |

A long paper is cut to its opening, where the methods stand, and the parts nearest the question that carry figures. Study details pass through `evidence.locate` like any quote. The reviewer is told which established findings the draft never cites. No profile relaxes a rule about evidence.

Claude Code and Codex are asked for more thought when writing and at deep depth. Deep research may take twice `RESEARCH_TIMEOUT_SECONDS`; no new round starts after 45% of the time, and no redraft after 65%. If time still runs out, the last complete draft is kept and marked.

`REVISION_MAX` can lower the redrafts. Every model call goes through `calls.py`, which waits out rate limits, shortens prompts that are too long and repairs invalid JSON once.

## Module ownership

| Module | Interface and responsibility |
| --- | --- |
| `run.py` | Bootstrap `.venv`, install the constrained runtime, and hand over to the application CLI. Standard-library-only; does not import application code before installation. |
| `src/cli.py` | Start a loopback-only server or perform a non-billing configuration/storage check. |
| `src/config.py` | Resolve environment, secret-safe settings, application paths and deployment constraints once. |
| `src/main.py` | Own application startup/shutdown, database ownership, sessions and HTTP middleware. |
| `src/api/` | Validate requests, present errors/results and stream progress. No LLM SDK is needed to serve the initial interface. |
| `src/services/provider_service.py` | Provider capabilities, endpoint validation and live account-model discovery. |
| `src/services/job_runtime.py` | Bound admission/concurrency, retain task ownership, interrupt work and close tasks on shutdown. |
| `src/services/research_service.py` | Execute the research graph and coordinate durable status/results with transient events. Graph imports are deferred until work starts. |
| `src/agents/` | The research loop above. `llm_factory.py` is the only place that constructs a provider client. |
| `src/agents/capacity.py` | How much each connection can read, check and write at once, and how long a run may take. The only place for limits that depend on the model. |
| `src/agents/origins.py`, `certainty.py` | Which sources share data, which page retells which study, and how sure a finding is. Models name candidates and concerns; these modules decide. |
| `src/agents/subscription.py` | Claude and ChatGPT plans. Runs the installed Claude Code or Codex once per model call, with no tools, no project files and no API keys in its environment, and turns its errors into advice. Codex answers made with a tool are discarded. Off in production. |
| `src/services/document_service.py` | The person's own PDF, text and Markdown files. Keeps their text, not the file, under `data/documents/`, named by content, and deletes it with the last investigation that used it. |
| `src/services/report_service.py`, `bibliography.py` | Typeset the PDF and write BibTeX from source records. |
| `src/repositories/` | Persist jobs, settings without credentials, reports, source records and evidence. |
| `src/db/` | Async storage, compatibility upgrades and local database process ownership. |
| `src/static/` | The interface. `app.js` owns routes, the question and the running view; `report.js` the report and its tabs; `evidence-map.js` the map; `markdown.js` safe rendering; `providers.js` and `oauth.js` connections; `workspace.js` preferences; `controls.js` the select control; `interactions.js` sliding selections, the passage preview, quick search and dialog dismissal. |

## Lifecycle and invariants

1. Configuration is loaded from the application root or an explicit `NOEVRA_ENV_FILE`; it never depends on where a shell happened to start. SQLite paths are resolved deterministically. Downloads are generated in memory; concurrent exports do not share a file. Installed wheels use the user's `.noevra` directory by default.
2. Startup acquires an OS lock for a local SQLite database before recovery runs. A second process cannot mark another running process's jobs interrupted. Closing the descriptor or process releases ownership; a stale filename is not an active lock.
3. The database directory is created before connection. Compatibility upgrades preserve existing columns/data and add only known missing columns. This additive upgrade path is intentionally limited; destructive or multi-version hosted migrations need a versioned migration system.
4. Admission records the job before its task starts. Task execution gets its own database session; a request-scoped session is never handed to a background task. Queue limits include active work.
5. Sources have stable IDs. Evidence must match retrieved passages, and source URLs come from the corpus. A contested claim needs supporting and weakening passages from different sources. If the second reading fails, the first reading stays and the report says the check did not finish. Agreement between models does not establish scientific truth.
6. Durable report state is committed before a terminal success event. Cancelled jobs cannot be overwritten by a late result. Shutdown cancels work and disposes database connections in `finally`.
7. After each finished step the run's state is saved as a checkpoint, without keys, addresses or the model connection. On restart, unfinished jobs are marked stopped. Nothing goes on by itself, since keys are not saved and a run spends quota: the person chooses to continue, `POST /research/{id}/resume` takes the connection again, which may be another model when the first is out of quota, and the graph enters after the last finished step with a new time limit. The checkpoint is removed once there is a report, or with the investigation.
8. SSE is an observation channel. Persisted job/report endpoints support reconnects and polling; in-memory events are not a durable queue or a cross-process event bus.

## Storage and credentials

SQLite and exports live under the data directory; no external database or queue is required locally. Browser credentials remain in tab memory and are excluded from saved job settings. Optional `.env` keys are server credentials. LangSmith tracing needs both `LANGSMITH_TRACING=true` and a key on the server, and is always off for jobs that use a key typed in the browser. Raw configuration errors must not print secret inputs.

`reading.py` opens only public web addresses: it resolves each host, refuses private and local networks, and checks every redirect again.

The ignored `data/` directory can still contain previously committed example fixtures. Those are not loaded as user history. Tests set a disposable data directory and empty credential environment before collection, and block unmocked provider HTTP traffic.

## Changes and verification

`scripts/quality.py` asks a real model five questions about invented places and studies, with the search answered from fixed texts: trials that disagree, a rule that was replaced, a study only mentioned, instructions planted in a page, and a question nobody studied. Code checks the reports. Run it on one compact and one wide connection after a change to the loop. It spends quota, so it is not part of `check.py`.

`scripts/check.py` runs lint, formatting, the Python tests in separate processes and the browser script tests.

Prefer fixes at the module that owns a behavior, then test through its interface: startup and real temporary storage for configuration/lifecycle; mocked HTTP protocols for provider adapters; graph-node contracts for research integrity; browser interactions and rendering tests for UI behavior. Do not add adapters for hypothetical platforms or split modules solely to reduce line count.
