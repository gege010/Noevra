<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-dark.png">
  <img src="docs/images/logo-light.png" alt="Noevra" width="380">
</picture>

### Ask a question. Find out what holds up.

A research agent that runs on your computer and lets you open the source passages behind cited claims.

[![CI](https://github.com/gege010/Noevra/actions/workflows/ci.yml/badge.svg)](https://github.com/gege010/Noevra/actions/workflows/ci.yml)
[![Python 3.11 and 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-0060c0)](pyproject.toml)
[![MIT License](https://img.shields.io/badge/license-MIT-0060c0)](LICENSE)

[Quick start](#quick-start) &nbsp;&nbsp; [How it works](#how-it-works) &nbsp;&nbsp; [Models](#connect-a-model) &nbsp;&nbsp; [Configuration](#configuration) &nbsp;&nbsp; [Development](#development)

</div>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/report-dark.webp">
  <img src="docs/images/report-light.webp" alt="A finished Noevra report on working from home: the question, 42 supported and 3 contested claims, the written answer with numbered citations, and a map of the evidence with the surest claims at the top">
</picture>

## Why Noevra

Most research assistants give you an answer with links. You still have to find out which sentence in which source stands behind it, and whether anything speaks against it. Noevra does that part of the work and shows it to you.

- **It argues with itself.** Agents search in three directions at once: primary evidence, independent checks and counter-evidence. Whatever is still open can send them back to search.
- **It quotes, and checks the quote.** Code finds each passage in the collected source, then a separate reading judges whether the passage really says it.
- **It says what it does not know.** Claims are marked supported, contested, unverified or out of date, and the report names what failed or stayed open.
- **It is yours.** Reports, sources and your own documents stay in a library on your computer. Use a model plan you already pay for, an API key or a local model.

## See the evidence

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/evidence-dark.webp">
  <img src="docs/images/evidence-light.webp" alt="The evidence view: claims as points on four levels of certainty, with lines from a contested claim to its sources, next to the quoted passages for and against it">
</picture>

Every point is a claim. The higher it stands, the surer it is, and the larger it is, the more independent sources hold it up. The sources lie underneath. Choose any point to see which of them support it and which weaken it, and read the quoted passages beside it.

## Quick start

You need Git and Python 3.11 or 3.12.

```sh
git clone https://github.com/gege010/Noevra.git
cd Noevra
python run.py
```

Open **http://127.0.0.1:8000**. The first start installs everything into a virtual environment inside the project; later starts reuse it. Press **Ctrl+C** to stop.

> [!TIP]
> If `python` is not the right version, use `py -3.11 run.py` on Windows or `python3 run.py` on macOS and Linux.

### Your first investigation

1. **Connect a model** in **Settings > Connections**. What is ready on your computer is already connected.
2. **Ask a question** and choose a depth. The **+** button adds your own PDF, text or Markdown files, or instructions for the agents.
3. **Start research**, or choose **Review the plan first** to edit the sub-questions and searches.
4. **Read and check.** A citation opens its passage, and **Evidence** shows how claims and sources connect.
5. **Ask further** below the report. The answer comes from the same sources and is checked the same way.
6. **Take it with you** as PDF, Markdown or BibTeX, or find it again in the **Library**.

| Depth | What it does | Usual time |
| --- | --- | --- |
| Quick | One round of searching and checking | 3 to 12 minutes |
| Standard | A second round for whatever is still open | 5 to 15 minutes |
| Deep | Up to three rounds, with more sources read | 8 to 30 minutes |

Stronger models read more and take longer.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/flow-dark.svg">
  <img src="docs/images/flow-light.svg" alt="The steps of a run: plan, search and read, check, write, review, cited report. Open questions go from check back to search. A review can ask for a redraft or send the agents back to search for missing evidence." width="100%">
</picture>

| Step | What happens |
| --- | --- |
| **Plan** | The question is split into sub-questions and searches in three directions. You can edit the plan first. |
| **Search and read** | OpenAlex, Crossref, arXiv, PubMed and the web are searched, reference lists followed, and public full text read. Retracted work is left out, and a news page leads to the study behind it where one can be found. |
| **Check** | Claims are drawn from exact passages and judged again by a separate reading. Sources that share data count once. |
| **Write** | The report is written from checked claims. Noevra tries to compare each sentence with its sources and may correct or remove unsupported wording. |
| **Review** | A reviewer accepts the draft, sends it back, or sends the agents back to search. |

Reference lists come from source records, never from a model. The [architecture](ARCHITECTURE.md) describes each step in detail.

> [!IMPORTANT]
> If the sentence check fails or finishes only in part, you may still see a draft with citations. Look for “Not every sentence could be compared with its sources.” A review warning can take its place. If no citations remain after the check, Noevra shows the evidence alone.
>
> A finished report is not peer review. Paywalled papers are often judged by their abstract, and the report says so. Check the original sources before you rely on a finding.

## Connect a model

| You have | What to do |
| --- | --- |
| **A Claude or ChatGPT plan** | Install [Claude Code](https://code.claude.com/docs/en/setup) or [Codex](https://developers.openai.com/codex/cli) on the same computer and sign in once with `claude auth login` or `codex login`. Research counts toward your plan's limits. Noevra never sees the sign-in token. |
| **An API key** | Choose Claude, OpenAI, Gemini, DeepSeek, Groq or OpenRouter in **Settings > Connections** and paste the key. The page links to where each key is made. |
| **A model on your computer** | Start Ollama or LM Studio, and Noevra finds it. |

Plans work only in your own local copy, not on a shared server. Providers may charge for requests. Even with a local model, source searches reach external services.

## On small screens too

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/phones-dark.webp">
  <img src="docs/images/phones-light.webp" alt="Noevra at phone size: the question field, a report, and the source behind a citation">
</picture>

The interface adapts from desktop to phone, in light and dark. Noevra listens only on your own computer by default, so read the [deployment guide](DEPLOYMENT.md) before you open it to other devices.

## Configuration

Noevra starts without any configuration. To keep keys between sessions, copy [.env.example](.env.example) to `.env`, fill in what you need and restart. Keys typed in the browser last only until you reload the tab.

Two search keys make a clear difference:

- **`OPENALEX_API_KEY`** gives fuller literature searches. Without one, OpenAlex allows about a hundred searches a day, which is a handful of investigations; it is free at [openalex.org](https://openalex.org).
- **`TAVILY_API_KEY`** adds web search with official sites and publication dates, for rules, prices and events. Without it, web search covers Wikipedia only.

<details>
<summary><b>Storage, backup, Docker and troubleshooting</b></summary>

<br>

| Task | How |
| --- | --- |
| Choose where research is saved | Set `NOEVRA_DATA_DIR` and leave `DATABASE_URL` empty. The default is `data/`. |
| Back up the library | Stop the server and copy the complete data directory. Each running workspace needs its own database. |
| Check a startup problem | Run `python run.py --check`. |
| Use another port | Run `python run.py --port 8001`. |
| Run with Docker | With Docker Compose 2.24 or newer, run `docker compose up --build`. Research is kept in a separate named volume. |
| Find a report or an action | Press Ctrl K, or Cmd K on a Mac. |

</details>

OAuth, passwords and hosting are covered in the [deployment guide](DEPLOYMENT.md).

## Development

FastAPI serves a plain HTML, CSS and JavaScript interface with no build step. LangGraph runs the agents, and SQLite keeps the library.

Run `python run.py --install`, then activate `.venv` with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` in Bash.

```sh
python -m pip install -r requirements-dev.txt -c constraints.txt
python scripts/check.py
```

The checks use temporary storage and no provider quota. The JavaScript tests need Node.js 22. [CI](.github/workflows/ci.yml) runs the tests on Windows and Linux.

| Document | What it covers |
| --- | --- |
| [PRODUCT.md](PRODUCT.md) | Who it is for and what it promises |
| [ARCHITECTURE.md](ARCHITECTURE.md) | How a run works and what must stay true |
| [DESIGN.md](DESIGN.md) | The interface and its rules |
| [DEPLOYMENT.md](DEPLOYMENT.md) | Settings, sign-in and hosting |
| [ROADMAP.md](ROADMAP.md) | Where the work stands and what is open |

## Contributing

See the [contribution guide](CONTRIBUTING.md) for local commands and testing guidance.

Report a problem in the [issues](https://github.com/gege010/Noevra/issues) with your operating system, Python version, the steps and what you expected. Remove keys and private research from logs first. For a code change, open a pull request that describes the behavior and the checks you ran.

## License

[MIT](LICENSE), maintained by [gege010](https://github.com/gege010). Bundled fonts and browser libraries carry their own licenses in [src/static](src/static/).
