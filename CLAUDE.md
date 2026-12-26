# Skillian - SAP BW AI Assistant

## Overview
Skillian is an AI-powered assistant for SAP BW data diagnostics. It uses a skill-based architecture where each skill (data_availability, data_investigation, ownership_check) provides domain-specific tools for querying and comparing SAP financial data.

## Tech Stack
- **Language**: Python 3.13
- **Framework**: FastAPI (backend API) + Streamlit (chat UI)
- **LLM**: LangChain with multiple providers (Ollama, Anthropic, OpenAI, custom OpenAI-compatible)
- **Database**: SQLite file by default or PostgreSQL (sessions), async via SQLAlchemy
- **Business data**: SAP Datasphere via hdbcli, or an offline SQLite fixture (`DEMO_MODE`)
- **Package manager**: uv
- **Linter**: ruff
- **Testing**: pytest with pytest-asyncio

## Project Structure
```
main.py              # FastAPI app entrypoint
app/
  api/               # REST routes and schemas
    routes.py        # API endpoints (chat, sessions, health)
    schemas.py       # Pydantic request/response models
    sessions.py      # Session store (SessionStore, Session, SessionInfo)
  cli/               # Typer CLI (skillian command)
  config.py          # pydantic-settings configuration
  connectors/        # Data connectors (datasphere, offline fixture)
  core/
    agent.py         # Agent loop — unified _run_loop() async generator
    registry.py      # SkillRegistry — skill/tool discovery and lookup
    skill_loader.py  # Loads skills from app/skills/<name>/ directories
    messages.py      # Conversation and Message types
    tool.py          # Tool abstraction (sync/async execution)
    yaml_tools.py    # YAML-based tool definition parser
  db/                # DB connection and models
  dependencies.py    # Dependency injection (wires config → Agent, SessionStore, etc.)
  llm/               # LLM provider factory (ollama, anthropic, openai, custom_openai, scripted)
  skills/            # Domain skills (data_availability, data_investigation, ownership_check)
    common.py        # Shared connector, source config, check statuses and validation
config/
  investigation_sources.yaml  # Tables, columns, versions and default filters (the query allowlist)
  fixture_data.yaml           # Invented rows for tests, evals and demo mode
evals/               # Questions with known answers, graded by code (run.py, scenarios.yaml)
ui/chat.py           # Streamlit chat frontend
tests/               # pytest test suite
```

## Common Commands
```bash
# Run API and UI on invented data (app/cli/demo_commands.py)
uv run ./skillian demo

# Run the API server
uv run uvicorn main:app --reload

# Run the Streamlit UI
uv run streamlit run ui/chat.py

# Run tests (unit only, skips integration)
uv run pytest

# Run tests with coverage
uv run pytest --cov=app --cov-report=term-missing

# Run integration tests (contacts the Datasphere system in .env)
uv run pytest -m integration

# Run the evals against the configured model, on offline data
uv run python -m evals.run --runs 3

# Lint
uv run ruff check .
uv run ruff format .

# Docker (full stack)
docker compose up --build

# CLI
uv run ./skillian --help
```

## Configuration
All settings are in `app/config.py` via pydantic-settings, loaded from environment variables or `.env` file. Key settings:
- `LLM_PROVIDER`: ollama | anthropic | openai | custom_openai | scripted (fixed rules, no AI, for demos)
- `LLM_TIMEOUT`: Seconds before LLM call times out (default 120)
- `TOOL_TIMEOUT`: Seconds before individual tool execution times out (default 150, must be more than 2 x `DATASPHERE_TIMEOUT`)
- `MAX_ITERATIONS`: Maximum agent loop iterations (default 15)
- `ANTHROPIC_EFFORT`: Thinking depth for Claude (default medium). Claude rejects `temperature`
- `API_KEY`: Shared bearer key for all endpoints except `/health`. Required when `ENV=production`
- `DEMO_MODE`: Use invented offline data instead of Datasphere
- `DATABASE_URL`: Session storage, by default the local file `skillian.db`
- `DATASPHERE_*`: Optional SAP Datasphere connection settings

## Agent Architecture

The agent (`app/core/agent.py`) uses a unified `_run_loop()` async generator that yields SSE events. Both `process()` (non-streaming) and `process_stream()` (streaming) are thin wrappers over this single loop, eliminating duplication.

Key patterns:
- **Timeouts**: LLM calls and tool executions are wrapped with `asyncio.wait_for()` using configurable timeouts from settings
- **Cached tool names**: Tool names are stored as a `frozenset` at init for O(1) lookup
- **Parallel tool calls**: All tool calls of one reply run at once. Results are stored directly after the reply, as Claude requires
- **Append-only history**: Never edit, reorder or drop earlier messages. Claude rejects its own thinking blocks if anything before them changed
- **Fingerprint**: `Agent.fingerprint` covers model, prompt and tools. Sessions stored with another fingerprint are not resumed

### System Prompt Structure

The base system prompt (`_BASE_PROMPT` in `agent.py`) has the sections Role, Instructions, Accuracy and Output Format. **Skill Domains** follows, generated from all registered skills via `registry.get_combined_system_prompt()`.

Keep prompts short and plain. Put required inputs and allowed values in the tool schema, and multi-step procedures in code. Run the evals before and after a prompt change.

### Diagnosis Rules

- Every data check returns `found`, `not_found` or `check_failed` (`CheckStatus`). A failed check must never lead to a root cause.
- Existence is decided by row count, not by amounts.
- Table and column names come from `investigation_sources.yaml`. Values are bound as parameters.
- `run_investigation` runs the whole decision tree and returns a typed `InvestigationResult`.

## Skills Architecture
Skills live in `app/skills/<name>/` and contain:
- `SKILL.md` — skill description, instructions, and few-shot examples (injected into system prompt)
- `tools.yaml` — tool definitions (name, description, parameters with optional `enum` and `pattern`)
- `tools.py` — tool implementations

Skills are discovered and registered automatically by `app/core/registry.py` and `app/core/skill_loader.py`.

### SKILL.md Prompt Conventions
- **Instructions section**: Domain facts and field aliases the model needs, not step-by-step procedures
- **Examples section**: Use `<examples>` / `<example>` tags with a user question and the exact tool call. These are injected into the system prompt as few-shot demonstrations via `skill_parser.py:_build_instructions()`
- Tool descriptions in `tools.yaml` should explain what the tool does, what it returns, and when to use it

## Sessions
`SessionStore` in `app/api/sessions.py` persists conversation history as JSON, in SQLite or PostgreSQL. Keep `app/db/models.py` working on both. Each operation uses its own short transaction, so none is open while the agent runs. Listing sessions uses a lightweight `SessionInfo` dataclass (metadata only, no Agent created).

## Time Tracking

Every request is instrumented with timing data (`app/core/agent.py`). `AgentResponse.timing` contains:

- `total_seconds` — end-to-end request duration
- `input_tokens`, `output_tokens` — totals for the request
- `llm_calls` — list of `{iteration, duration_seconds, input_tokens, output_tokens}` per LLM invocation
- `tool_calls` — list of `{tool, duration_seconds}` per tool execution

Streaming emits `llm_response` and augmented `tool_result` events with `duration_seconds`. The `done` event includes the full `timing` summary. The non-streaming `ChatResponse` also includes `timing` and per-tool `duration_seconds` in `ToolCall`.

## Testing Conventions
- Unit tests run by default (`pytest`), integration tests are marked with `@pytest.mark.integration`
- Async tests use `pytest-asyncio` with `asyncio_mode = "auto"`
- Unit tests ignore `.env` (see `tests/conftest.py`) and use `FixtureConnector` instead of mocked SQL results
- Every test gets its own SQLite file. Set `TEST_DATABASE_URL` to run `tests/test_sessions.py` on PostgreSQL
- Test files follow `test_<module>.py` naming
