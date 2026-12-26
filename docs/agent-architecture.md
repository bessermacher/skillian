# Agent Architecture

This document explains how the Skillian agent works end-to-end: how skills are defined and loaded, how the agent loop processes requests, and how tools are executed.

---

## Overview

Skillian follows a simple pipeline:

```
User message
    → Agent receives message
    → LLM decides which tools to call
    → Agent executes tools
    → LLM summarises results
    → Response returned to user
```

The agent is a **ReAct-style loop**: the LLM reasons about what to do, acts by calling tools, observes the results, and repeats until it has a final answer. Multi-step diagnostics run inside a single tool, so the order of the steps never depends on the LLM.

---

## Core Components

### 1. Skill (`app/core/skill.py`)

A **Skill** is a domain-specific capability. It is defined as a Protocol with these properties:

| Property | Type | Purpose |
|---|---|---|
| `name` | `str` | Unique identifier (e.g. `"data-investigation"`) |
| `description` | `str` | What the skill does |
| `tools` | `list[Tool]` | Callable functions the LLM can invoke |
| `system_prompt` | `str` | Domain instructions injected into the system message |

Skills are implemented by `ConfiguredSkill` (`app/core/configured_skill.py`), a dataclass populated from config files rather than hand-written Python classes.

### 2. Tool (`app/core/tool.py`)

A **Tool** is a single callable function exposed to the LLM:

```python
@dataclass(frozen=True)
class Tool:
    name: str                        # Unique name across all skills
    description: str                 # Shown to LLM in tool schema
    function: Callable[..., Any]     # The implementation
    input_schema: type[BaseModel]    # Pydantic model for validation
```

Execution flow:
1. **Coerce** — fix harmless LLM type mistakes (`{}` → `[]`, `1110` → `"1110"`, etc.)
2. **Validate** — run through the Pydantic schema. Unknown arguments are rejected, and the problems are returned to the LLM so that it can correct the call
3. **Call** — invoke the function (supports both sync and async)

The `to_langchain_tool()` method converts the Tool to a dict with a JSON schema, which is what the LLM sees when deciding which tools to call.

### 3. SkillRegistry (`app/core/registry.py`)

The registry is the central index. It holds all skills and provides:

- **`register(skill)`** — adds a skill, rejects duplicate names or tool names
- **`get_tool(name)`** — routes a tool name to the correct skill and returns the Tool
- **`get_all_tools()`** — flat list of every tool from every skill
- **`get_combined_system_prompt()`** — merges all skill instructions into one prompt

The registry enforces **global tool name uniqueness** — no two skills can define a tool with the same name. This is critical because the LLM sees a flat list of tools with no skill prefix.

### 4. Conversation (`app/core/messages.py`)

A simple message list with four roles:

| Role | LangChain type | Purpose |
|---|---|---|
| `SYSTEM` | `SystemMessage` | Base prompt + all skill instructions |
| `USER` | `HumanMessage` | User input (and nudges) |
| `ASSISTANT` | `AIMessage` | LLM responses (may include tool calls) |
| `TOOL` | `ToolMessage` | Tool execution results |

The conversation is **append-only**. Current Claude models reject a request if the system prompt, the tools or an earlier message changed after they produced a thinking block. For the same reason, replies are stored with their original content blocks.

`Agent.fingerprint` identifies the model, system prompt and tools. It is stored with each session, and a session with a different fingerprint is not resumed: the user gets a new one.

The conversation is converted to LangChain message objects before each LLM call via `_convert_to_langchain_messages()`.

---

## Skill Loading Pipeline

Skills are loaded from the filesystem at startup. Each skill lives in its own directory under `app/skills/`.

### Directory Structure

```
app/skills/<skill_name>/
├── SKILL.md          # Metadata + instructions (required)
├── tools.yaml        # Tool definitions (required for tools)
└── tools.py          # Tool implementations (required for tools)
```

### SKILL.md Format

Uses YAML frontmatter for metadata, followed by markdown sections for instructions:

```markdown
---
name: data-investigation
description: Diagnose why data is missing from a report.
version: "1.0.0"
domain: sap
tags: [investigation, diagnostics]
connector: datasphere
---

Instructions for the LLM go here as markdown.

## Instructions

Detailed step-by-step instructions...

## Capabilities

- Capability one
- Capability two
```

The `skill_parser.py` module parses the frontmatter and extracts markdown sections (`Instructions`, `Capabilities`, `When to Use`, `Examples`) into structured data. The combined instructions become the skill's `system_prompt`.

### tools.yaml Format

```yaml
tools:
  - name: check_data_availability
    description: Check if data exists in a table for given filters.
    parameters:
      - name: table
        type: string
        required: true
        description: Table name
      - name: filters
        type: object
        required: false
        description: Column:value filter pairs
    implementation: app.skills.data_availability.tools:check_data_availability
```

Each tool definition specifies:
- **name** — unique tool name
- **description** — shown to the LLM
- **parameters** — typed, validated inputs (supports: `string`, `integer`, `number`, `boolean`, `array`, `object`, nested objects), optionally limited with `enum` or `pattern`
- **implementation** — `module.path:function_name` pointing to the Python function

### Loading Process (`app/core/skill_loader.py`)

```
SkillLoader.load_all_skills()
    → discover_skills()        # find dirs with SKILL.md
    → for each skill:
        → parse_skill_md()     # extract metadata + instructions
        → load_tools_from_yaml()  # parse YAML, build Pydantic schemas, load functions
        → build ConfiguredSkill
    → return list of skills
```

The `yaml_tools.py` module handles:
1. Parsing the YAML tool definitions
2. Building Pydantic input schemas dynamically via `create_model()`
3. Loading implementation functions via `importlib.import_module()`
4. Injecting connectors into tools that need them (detected by inspecting function signatures for a `connector` parameter)

---

## Agent Loop

The agent (`app/core/agent.py`) orchestrates the full request-response cycle.

### Initialisation

```python
Agent(chat_model, registry, max_iterations=15, llm_timeout=120.0, tool_timeout=150.0)
```

At init:
1. Collect all tools from the registry
2. Cache tool names as a `frozenset` for O(1) lookups
3. Bind tools to the LLM via `chat_model.bind_tools(langchain_tools)`
4. Build the system prompt: base prompt + `registry.get_combined_system_prompt()`

### The Loop (`_run_loop`)

Both `process()` (non-streaming) and `process_stream()` (streaming) delegate to a single `_run_loop()` async generator. This eliminates duplication — there is one loop, two thin wrappers.

```
_run_loop(user_message):
    add user message to conversation

    while iterations < max_iterations:
        yield "thinking" event

        convert conversation → LangChain messages
        call LLM (with timeout)
        yield "llm_response" event

        if LLM returned tool calls:
            record assistant message with tool calls
            yield a "tool_call" event for each
            execute all tools in parallel (with timeout)
            record the results, in the order of the calls
            yield a "tool_result" event for each

            continue  ← loop back for next LLM turn

        if no tool calls:
            extract text content
            check if nudge is needed
            if nudge:
                add nudge to conversation
                continue  ← loop back

            yield "text_delta" event
            yield "done" event
            return

    yield "done" with finished=False  ← max iterations reached
```

### Event Types

The loop yields SSE-style events:

| Event | When | Data |
|---|---|---|
| `thinking` | Start of each iteration | `{iteration}` |
| `llm_response` | After LLM call completes | `{iteration, duration_seconds, input_tokens, output_tokens}` |
| `tool_call` | Before tool execution | `{tool, args}` |
| `tool_result` | After tool execution | `{tool, result, duration_seconds}` |
| `text_delta` | Final text response ready | `{content}` |
| `done` | Loop finished | `{response, tool_calls, finished, timing}` |

### Timeouts

Both LLM calls and tool executions are wrapped with `asyncio.wait_for()`:

- **LLM timeout** (default 120s) — if the model takes too long, the loop yields `done` with a timeout error message
- **Tool timeout** (default 150s) — if a tool hangs, it returns a JSON error and the loop continues. It must be more than twice `DATASPHERE_TIMEOUT`, because an investigation makes two queries in sequence

---

## Nudge System

Small local models sometimes write tool calls as text or return an empty response. The nudge system detects these cases and redirects the LLM.

The `_select_nudge()` method checks, in order:

| Check | Condition | Nudge |
|---|---|---|
| **Malformed tool calls** | `response.invalid_tool_calls` is non-empty | "Your tool calls were malformed, retry with correct JSON" |
| **Tool calls as text** | Response text contains `{"name": "<tool_name>"` patterns | "You wrote a tool call as text, so it did not run" |
| **Empty response** | No text content after tool calls were made | Builds a nudge containing all tool results and asks LLM to summarise |

When a nudge is selected:
1. The current (bad) LLM response is added as an assistant message, unless it is empty
2. The nudge is added as a user message
3. The loop continues to the next iteration

This is invisible to the actual user — nudges appear as internal user messages in the conversation.

---

## Investigations (`app/skills/data_investigation/tools.py`)

`run_investigation(company_code, fiscal_period, version, group_account)` runs the whole decision tree in one call:

```
Reporting table (CV_ZBC_AA61, or CV_ZBC_AA62 for forecast)
├── check failed                 → inconclusive
├── rows in a legal scope        → data_present, or data_nets_to_zero
├── rows only in S_NONE          → check ownership
│   ├── check failed             → inconclusive
│   ├── found                    → consolidation_incomplete
│   └── not found                → not_in_scope
├── rows in other scopes only    → non_standard_scope
└── no rows                      → check the BPC mart (CV_ZFI_AA01)
    ├── check failed             → inconclusive
    ├── rows                     → reporting_load_missing
    └── no rows                  → upstream_missing
```

It returns the outcome, a conclusion, recommended actions, the filters that were applied (including defaults) and the evidence from each check.

Rules that keep the diagnosis correct:

- **Every check has three results:** `found`, `not_found` and `check_failed`. A failed check always ends as `inconclusive`, never as a root cause.
- **Rows decide whether data exists**, not amounts, because amounts can net to zero.
- **Only tables and columns in `config/investigation_sources.yaml` can be queried**, and values are always bound as parameters.
- **The version-to-table map lives only in that config file.** `tools.yaml` repeats the codes for the LLM, and a test keeps the two in step.

## Offline data and evals

`FixtureConnector` (`app/connectors/fixture.py`) runs the same SQL on in-memory SQLite with the invented rows in `config/fixture_data.yaml`. It is used by the unit tests, by `DEMO_MODE` and by the evals.

`evals/run.py` asks the configured model the questions in `evals/scenarios.yaml` and grades the answers with code: the extracted parameters, the outcome, required and forbidden statements, and that every larger number appears in a tool result. `tests/test_evals.py` checks the scenarios and graders without a model.

---

## Timing

Every request is instrumented:

```python
timing = {
    "total_seconds": 4.231,        # end-to-end duration
    "input_tokens": 3900,
    "output_tokens": 420,
    "llm_calls": [
        {"iteration": 1, "duration_seconds": 1.2, "input_tokens": 1950, "output_tokens": 210},
        {"iteration": 2, "duration_seconds": 0.8, "input_tokens": 1950, "output_tokens": 210},
    ],
    "tool_calls": [
        {"tool": "run_investigation", "duration_seconds": 0.9},
    ],
}
```

---

## Configuration

Key settings from `app/config.py`:

| Setting | Default | Description |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | LLM backend: ollama, anthropic, openai, custom_openai |
| `LLM_TIMEOUT` | `120` | Seconds before LLM call times out |
| `TOOL_TIMEOUT` | `150` | Seconds before tool execution times out |
| `MAX_ITERATIONS` | `15` | Maximum agent loop iterations |
| `API_KEY` | none | Shared key for all endpoints except `/health`. Required in production |
| `DEMO_MODE` | `false` | Use invented offline data instead of Datasphere |

---

## Dependency Wiring (`app/dependencies.py`)

Singletons (cached via `@lru_cache`):
- LLM provider → chat model
- Business database connector
- Datasphere connector (or the fixture connector in demo mode)
- Skill loader (receives connectors)
- Skill registry (receives loaded skills)

Per-request:
- Agent (needs fresh conversation state)
- Session store (each operation uses its own short transaction)

```
Config
  → LLM Provider → Chat Model ──────────────────┐
  → Connectors → Skill Loader → Skill Registry ──┤
                                                  ▼
                                               Agent
```

---

## Adding a New Skill

1. Create `app/skills/<name>/SKILL.md` with frontmatter and instructions
2. Create `app/skills/<name>/tools.yaml` with tool definitions
3. Create `app/skills/<name>/tools.py` with implementations

The skill will be discovered and loaded automatically at startup. No registration code needed.

### Checklist

- [ ] Tool names are globally unique (no collision with other skills)
- [ ] `SKILL.md` has `name` and `description` in frontmatter
- [ ] `tools.yaml` `implementation` paths use `module.path:function_name` format
- [ ] Tool functions accept the parameters defined in `tools.yaml`
- [ ] If the tool needs a database connector, include a `connector` parameter in the function signature
