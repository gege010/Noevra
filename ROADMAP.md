# Roadmap

Where the work stands. Update this file with every change that finishes or opens an item.

## Now: 3.2.0

- A clean, neutral interface in light and dark: one centred question field, one accent colour, the evidence map as the only bold element. It replaces the nautical chart look of 3.1.0, which was never released.
- Each report in the library carries a small map of its own evidence.
- Claims can be opened from the report heading, filtered by status with counts, and followed to their passages along a drawn line.
- Short choices are shown whole as segmented controls.

The main pages were checked between 375 and 1280 pixels wide, in light and dark, the controls by keyboard, and the colour tokens for text contrast of at least 4.5:1. The running view and the plan page were checked with recorded data, not a new run.

## 3.0.0

- A research loop that returns to search for open questions, reads public full text, and has a second reading judge every passage.
- A plan the person can edit before any search is spent.
- A new interface: evidence map, citation inspector, notes, library with status counts, day and night charts, mobile layout.
- Exports in Markdown, PDF and BibTeX built from source records.
- Reports in English and Indonesian.

Checked with real runs on Groq `openai/gpt-oss-20b`: two at standard depth and one at quick depth, one of them in Indonesian.

## Next

- **Check deep depth with a real run.** Only quick and standard have been tried with a live model.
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
