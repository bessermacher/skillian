# Skillian

An assistant for SAP BW data issues. Ask why data is missing from the Consolidated Management
PnL report, and it checks the reporting tables, the BPC mart and company ownership in SAP
Datasphere, then explains what it found.

The checks and the conclusion come from code. The language model only works out what you are
asking about and writes the answer.

## Run the demo

You need [uv](https://docs.astral.sh/uv/). SAP, Docker and an AI model are not required.

```bash
uv run ./skillian demo
```

This opens the chat on http://localhost:8501 and stops with Ctrl+C. The SAP data is invented.
Each company shows a different problem:

| Question | Cause |
|---|---|
| No data for company 2200 in January 2025 | Not in the consolidation scope |
| Why is company 3300 missing in January 2025? | Consolidation did not finish |
| Company 4400 is empty in the PnL for January 2025 | Reporting load did not run |
| Data for company 5500 is missing in January 2025 | Never arrived from the source |
| The PnL shows nothing for company 6600 in January 2025 | Postings cancel out |
| Actuals are missing for company 1110 in December 2024 | Data is there, check the report filters |

The data is in [config/fixture_data.yaml](config/fixture_data.yaml). Edit it and restart to show
something else. Chats are kept in `skillian.db`, which you can delete at any time.

The demo uses the model configured in `.env`. If that is Ollama and it is not running, answers
follow fixed rules instead: they need a company code and a period, and handle nothing else.

### Connect Claude

Copy `.env.example` to `.env` if you have none, and set:

```bash
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_MODEL=claude-sonnet-5-6
```

Create the key and buy credit in the [Claude Console](https://platform.claude.com). A Claude.ai
subscription does not include API use. `uv run ./skillian demo` checks the key and the model before
it starts.

## Use it with Datasphere

Set the `DATASPHERE_*` values in `.env` and leave `DEMO_MODE` off. Then check that the views have
the columns that Skillian expects. This reads no business data:

```bash
uv run pytest -m integration tests/test_datasphere_integration.py
```

Set `API_KEY` before anyone else can reach the API. It is one shared key: it does not tell users
apart or limit which companies they can see.

Start the API and the chat separately:

```bash
uv run uvicorn main:app           # API on http://localhost:8000
uv run streamlit run ui/chat.py   # chat on http://localhost:8501
```

`docker compose up --build` runs both with PostgreSQL and expects Ollama on the host.

## Tests and evals

```bash
uv run pytest                      # unit tests, no services needed
uv run python -m evals.run         # 35 questions against your configured model
```

Run the evals before and after changing a model, a prompt or a tool description. Scenarios are in
[evals/scenarios.yaml](evals/scenarios.yaml).

## More

- [How the agent works](docs/agent-architecture.md)
- [How to add a skill](docs/guides/SKILL_CREATION_GUIDE.md)
