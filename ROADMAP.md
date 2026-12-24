# Roadmap

Where the work stands. Update this file with every change that finishes or opens an item.

## Now: 3.4.0

- Every sentence, heading and table row of a draft is compared with its sources. What they do not state is corrected or removed, a wrong citation is replaced by the right one, and the method page lists each change.

Measured on two saved reports with known faults: it removed the invented and misread statements and kept the true findings. Then tried in three live quick runs, two of them in Indonesian. The model decides each case, so results vary between runs, and a loose summary can still pass. Quick runs now take up to about three minutes when the provider limits requests per minute.

## 3.3.0

- Search keeps to the pace each public index asks for. When one does not answer, Crossref and PubMed fill in, and the report says which index was missing.
- Papers held in open access by PubMed Central are read in full, even when OpenAlex is unavailable.
- The second reading sees the whole sentence a quote was cut from and names what each side compares. Figures from unverified claims never reach the writer.
- Quick search (Ctrl or Cmd K), a passage preview on every citation, sources that open from the map, a report bar that stays in reach, and a clock on running investigations.
- A plan being edited survives a reload, without the key. The chosen model is remembered for each provider.

Checked with real quick runs on Groq `openai/gpt-oss-20b`, read against their passages. Pages were checked at 375, 900 and 1440 pixels, in light and dark.

Known limits: on one saved false comparison the second reading caught the error in one of two tries, so a "supported" mark still deserves a look at its passage.

## 3.2.0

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
