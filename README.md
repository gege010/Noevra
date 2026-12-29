# Noevra

[![CI](https://github.com/gege010/Noevra/actions/workflows/ci.yml/badge.svg)](https://github.com/gege010/Noevra/actions/workflows/ci.yml)

Noevra is a local agentic researcher. Ask a question and its agents plan the search, read the sources, look for evidence against their own findings, and go back for whatever is still missing. You get a cited report in which every claim opens the exact passage behind it.

![A finished investigation: a triangular map links each claim to the sources that support it, next to the claims and their quoted passages](docs/images/evidence-map.jpg)

- **See what holds up.** Each claim is marked supported, contested, unverified or out of date.
- **Check the passage.** Quotes are matched against the source text, then judged by a separate reading.
- **Steer the work.** Review and edit the plan before any search runs.
- **Bring your own documents.** Add PDF, text or Markdown files and they are read beside what the search finds.
- **Ask further.** Question a finished report. The answer comes from its sources and every sentence is checked against them.
- **Keep it.** Investigations stay in a searchable library on your computer, with export to PDF, Markdown and BibTeX.

## Quick start

Install Git and Python 3.11 or 3.12, then run the following commands.

```sh
git clone https://github.com/gege010/Noevra.git
cd Noevra
python run.py
```

Open **http://127.0.0.1:8000**. The first launch downloads dependencies into a project-local virtual environment. Later launches reuse it. On Windows you can use `py -3.11 run.py`. On macOS or Linux use `python3 run.py` if needed. Press **Ctrl+C** to stop the server.

## Run your first investigation

1. Open **Settings**, then **Connections**. Whatever is ready on this computer is already connected: Claude Code, Codex, a key in `.env`, a running Ollama or LM Studio. For anything else choose **Connect** and paste a key. Then pick a model by its exact version.
2. Type a question and choose a depth. Quick takes about 3 to 12 minutes, standard 5 to 15, deep 8 to 30. Stronger models read more and take longer.
3. Choose **Start research**, or **Review the plan first** to edit the sub-questions and searches.
4. Read the report. Choose a citation to see its passage, or open **Evidence** to see how the claims and sources connect.
5. Ask about anything the report left out in **Ask about this report**, below the text.
6. Find it again in **Library**. **Export** offers PDF, Markdown and BibTeX.

The workspace starts without credentials. Running research requires a model connection and network access for source retrieval. Model and search providers may charge for requests. Even with local inference, enabled source searches reach external services. Check the original sources before relying on a finding.

## Configuration and storage

| Task | Where to start |
| --- | --- |
| Use a Claude or ChatGPT plan | Install [Claude Code](https://code.claude.com/docs/en/setup) or [Codex](https://developers.openai.com/codex/cli) on the same computer and sign in there once (`claude auth login` or `codex login`). Then open **Settings > Connections**. Research counts toward your plan's usage limits. Noevra never sees the sign-in token. This works only for your own local copy, not on a shared server. |
| Connect a hosted model | Choose Claude API, OpenAI API, Gemini API, DeepSeek API, Groq API or OpenRouter in **Settings > Connections**, and paste a key. The page links to where each key is made, and the model list comes from the provider. |
| Configure server-side credentials | Copy [.env.example](.env.example) to `.env`, fill the settings you need, and restart. Credentials entered through the browser last only for the current tab session. |
| Get fuller searches | OpenAlex often refuses searches without a key. Request a free one at [openalex.org](https://openalex.org), set `OPENALEX_API_KEY` in `.env`, and restart. |
| Research rules, prices and events | Set `TAVILY_API_KEY` in `.env` for web search with official sites and publication dates. Without it, the web search covers Wikipedia only. |
| Find a report or an action | Press Ctrl K, or Cmd K on a Mac. |
| Choose where research is saved | Set `NOEVRA_DATA_DIR` and leave `DATABASE_URL` empty to use SQLite there. The local launcher defaults to `data/`. |
| Back up the library | Stop the server and copy the complete data directory. Each running workspace needs its own database. |
| Check a startup problem | Run `python run.py --check`. If the port is busy, try `python run.py --port 8001`. |
| Run with Docker | With Docker Compose 2.24 or newer, run `docker compose up --build`. Compose stores research in a separate named volume. |

For OAuth setup, deployment settings, and hosting requirements, read the [deployment guide](DEPLOYMENT.md).

## Development

FastAPI serves a plain HTML, CSS and JavaScript interface with no build step. LangGraph runs the agents. See the [architecture](ARCHITECTURE.md) for the research loop, the [design notes](DESIGN.md) for the interface, and the [roadmap](ROADMAP.md) for what is open.

Run `python run.py --install`, then activate `.venv` with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` in Bash. Install the development dependencies and run the same checks as CI. The JavaScript tests require Node.js 22.

```sh
python -m pip install -r requirements-dev.txt -c constraints.txt
python -m pip check
python scripts/check.py
```

Automated tests isolate storage and provider traffic. The [CI workflow](.github/workflows/ci.yml) also checks startup, compiles the source, and builds a wheel on Windows and Linux.

## Help and contributions

Maintained by [gege010](https://github.com/gege010). For help or bug reports, open a [GitHub issue](https://github.com/gege010/Noevra/issues) with your operating system, Python version, steps to reproduce, and expected result. Remove credentials and private research content from logs. For code changes, open a pull request describing the behavior and the checks you ran.

## License

Noevra is distributed under the [MIT License](LICENSE). Bundled fonts and browser libraries include their own licenses in [src/static](src/static/).
