# Roadmap

Where the work stands. Update this file with every change that finishes or opens an item.

## Now: 1.0.0

The version stays here until the owner approves a new one. Finished work is added to this list.

- **Research.** A loop that returns to search for open questions and reads public full text. A second reading judges every passage, and every sentence of the report is compared with its sources; the method page lists what was changed.
- **Sources.** Search keeps to each index's pace. When one does not answer, others fill in and the report says which was missing.
- **Models.** A Claude or ChatGPT plan through Claude Code or Codex on the same computer, API keys for six providers, or a local endpoint.
- **Reading and writing.** Each model chooses its papers, reads their methods and results, records how each study was done and revises its own draft. Small or metered models do this in short steps; capable ones read papers nearly whole and write longer, argued reviews.
- **Interface.** One question field, an editable plan, the evidence map, passage previews, notes, quick search and a library, in light and dark.
- **Output.** Reports in English and Indonesian; Markdown, PDF and BibTeX built from source records.

Known limits: the model decides whether a passage or sentence holds up, so results vary between runs and a loose summary can still pass. A "supported" mark still deserves a look at its passage. Small models can still mistake a study's comparison group, for example calling a normal diet "calorie restriction"; a capable model is the better choice when the answer matters.

## Next

- **Check deep depth on more subjects.** It has been tried once with a live model, and one round was enough there.
- **Measure research quality.** A fixed set of questions with known answers: contradictory studies, outdated facts, invented citations, instructions hidden in pages, too little evidence.
- **Notice shared origins.** Two papers on the same dataset, or a preprint and its article, should not count as two independent stations.
- **Resume after a restart.** An interrupted investigation is marked and must be run again.

## Later

- Follow-up questions that build on an earlier report's evidence.
- Notes stored with the library, so they are not tied to one browser.
- Upload of the person's own PDFs as sources.
- A library longer than the latest 100 investigations.

## Never checked

OAuth sign-in with real accounts, a full accessibility audit, a load test, a run on macOS, a local container build.

## Before any public, multi-user release

Accounts and ownership of every job, durable jobs and events across workers, quotas per person, managed secrets, versioned database migrations, monitored backups and a security test of page fetching.
