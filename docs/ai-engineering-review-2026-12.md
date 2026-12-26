# AI Engineering Review: December 2026

Reviewed at commit `db9a503` (2026-02-24), on 2026-12-26. No code was changed.

## Summary

The core idea has held up well: a fixed, code-driven investigation playbook, with an LLM used only to understand the question and explain the answer. The problems are around that core.

1. **The playbook can report a wrong root cause with full confidence.** If Datasphere is unreachable, the user is told "Data missing from consolidation entirely". Forecast questions always query the wrong version. Fix this before anything else.
2. **Neither cloud provider default will work.** The default Claude model was retired in June 2026. The default OpenAI model shuts down on 14 January 2027.
3. **There are no evals.** All 200 unit tests pass with every defect in section 1 present.
4. **SAP published an API policy in April 2026 that restricts autonomous AI access to SAP APIs.** Ask SAP how it applies to this design before investing further.
5. **Several hundred lines of AI plumbing can be deleted.** The nudges, `record_finding`, and the RAG pipeline mostly compensate for early-2026 small models, or serve a knowledge base of about 900 tokens.

### Priorities

Effort is relative: S = a contained change, M = several files, L = a design change.

| # | Change | Why | Effort |
|---|---|---|---|
| 1 | Separate "query failed" from "no data" | Wrong diagnoses | S |
| 2 | Pass the version filter; require company and period | Wrong diagnoses | S |
| 3 | Replace retired models; stop sending `temperature` to Claude | Provider does not work | S |
| 4 | Get SAP's position on the API policy | Could change the architecture | S |
| 5 | Add a fixture connector and a scenario eval suite | Makes every later change measurable | M |
| 6 | Collapse the playbook into one `run_investigation` tool | Removes most of the agent's complexity | M |
| 7 | Take RAG out of the request path | Broken on Claude, duplicates data, little value | S |
| 8 | Add authentication, a table allowlist and per-user data access | Needed before real users | M |
| 9 | Add tracing and token usage | Cannot see cost or failures today | M |
| 10 | Replace the hand-written loop with `create_agent` | Token streaming, retries, fallback | M |
| 11 | Expose the tools over MCP | Reuse from other assistants | M |

---

## 1. Correctness: wrong diagnoses

I reproduced each of these by running the real agent, playbook and skill code against a fake connector and a scripted model.

| Situation | What the user is told | Cause |
|---|---|---|
| Datasphere is down | "Data missing from consolidation entirely. The issue is upstream of the BPC mart." | An error returns `data_found: false` ([tools.py:212](../app/skills/data_availability/tools.py#L212)) and the playbook reads only that flag ([playbook.py:157](../app/core/playbook.py#L157)) |
| The ownership query times out | "Company was removed from scope for this period." | An error returns `result: None`, which is handled as "not found" ([playbook.py:228](../app/core/playbook.py#L228)) |
| Forecast, version 021 | "Data missing..." | The SQL filters `ZVERSION = '001'` on the forecast table. The playbook drops the version ([playbook.py:133](../app/core/playbook.py#L133)) and the config default fills in 001 |
| Versions 002, 003, 004 | Version 001 results, labelled as the requested version | Same cause. This can also produce a false "all normal" |
| Rows exist but sum to zero | "Data missing..." | `data_found` tests for non-zero totals, not for rows ([tools.py:187](../app/skills/data_availability/tools.py#L187)) |
| No company or period given | Runs unfiltered on the reporting table, then with `ZCOMPCODE = ''` on the mart, and reports a root cause | Nothing requires those inputs before the playbook starts |
| Two companies in one question | The first company is investigated twice and the second never | An investigation is never marked complete, so the second start is refused, yet its `next_step` still triggers the playbook ([tools.py:66](../app/skills/data_investigation/tools.py#L66)) |

**What to do**

- Give every check three outcomes: `found`, `not_found`, `check_failed`. Any `check_failed` must end in "Inconclusive: could not query X", never in a root cause.
- Count rows as well as measures. "Rows exist but net to zero" is a separate and useful finding.
- Show the default filters (`ZVERSION`, `ZGRPACCT`) in the answer. They are applied silently today, and they change its meaning.
- Keep the version-to-table map in one place. It now exists in `investigation_sources.yaml`, `data_investigation/tools.py`, `SKILL.md` and the knowledge file.

---

## 2. Models and providers

| Setting | Today | Status | Suggested |
|---|---|---|---|
| Anthropic | `claude-sonnet-4-20250514` | Retired 15 June 2026 | `claude-sonnet-5-6` ($2 / $10 per million tokens), the like-for-like successor |
| OpenAI | `gpt-4o` | [Shuts down 14 January 2027](https://developers.openai.com/api/docs/deprecations.md) | OpenAI recommends `gpt-6-luna` |
| Ollama | `llama3.2`, `qwen2.5:7b` or `qwen2.5:14b`, depending on the file | Three different defaults, all older models | A current Qwen or Gemma, chosen with the eval suite. Public rankings disagree too much to rely on |

Changing the Claude model name is not enough:

- **`temperature` is rejected.** Current Claude models return a 400 for non-default sampling settings. The provider always sends `0.1` ([anthropic.py:15](../app/llm/anthropic.py#L15)). Control depth with `effort` instead.
- **`max_tokens=4096` is too low.** Thinking is always on in these models and counts towards the limit. Start at 16,000.
- **Thinking blocks are tied to their conversation.** Sessions already store the original system prompt, which is right, but the tool list comes from the current code. After a deployment that changes tools, resuming an old session can fail. Store a prompt and tool version with each session, and start a new conversation when it differs.
- **Data retention differs by model.** `claude-opus-5-6` ($4 / $20) requires 30-day retention, while Sonnet 5.6 does not. That matters for financial data.

Dependencies are also about ten months behind: `langchain-anthropic` is locked at 1.3.1 (now 1.9.3) and `anthropic` at 0.76 (now 2.25). Upgrade them together with the model change.

Once section 4 is done, the LLM only extracts parameters and writes a summary. A small model such as `claude-haiku-5-5` ($0.10 / $0.50) or a local one may be enough. Let the evals decide.

---

## 3. Evals: the biggest missing piece

The 2026-02 prompt audit rated the prompts against vendor guides, but nothing measures whether the assistant gives the right diagnosis. No prompt, model or refactoring change can be judged without that.

There is also a practical blocker. All three skills need a live Datasphere connection, and the local Postgres seed data holds different tables (`fi_reporting`, `consolidation_mart`, `bpc_reporting`) that no skill uses. **The product cannot be run end to end offline.**

1. **Add a fixture connector** with the same `execute_sql` method, backed by DuckDB or SQLite and loaded with small `CV_ZBC_AA61`, `AA62`, `AA08Z` and `CV_ZFI_AA01` tables. It also gives you a demo mode.
2. **Write 30 to 50 scenarios.** Start with every playbook branch and every row in section 1, then add real past tickets. Include aliases ("CoCd", "Dec 24"), missing parameters, two companies, and questions that should not start an investigation.
3. **Grade with code first:** correct company, period and version extracted; correct root-cause code; every number in the answer present in a tool result. Use an LLM judge only for clarity, and check it against your own ratings.
4. **Run several times per scenario** and track pass rate, latency and cost. Run a small set in CI. The repository has no CI today.

```yaml
- id: forecast-present-legal-scope
  question: "Is forecast data there for CoCd 1110 in Dec 2024?"
  fixture: forecast_ok
  expect:
    params: {company_code: "1110", fiscal_period: "2024012", version: "021"}
    outcome: data_present
    must_not_claim: [upstream_missing]
```

Plain pytest is enough to begin with. Consider a framework such as Inspect when you need its reporting.

---

## 4. Agent design: make the playbook a tool

The playbook is already deterministic, yet it imitates an LLM. It writes fake assistant tool calls into the conversation, and `record_finding` exists so the model can report results back to code that already has them. One investigation can add 12 messages, and the nudge logic then checks that the model followed steps it never controlled.

```python
class InvestigationResult(BaseModel):
    outcome: Literal["data_present", "not_in_scope", "consolidation_incomplete",
                     "reporting_load_missing", "upstream_missing", "inconclusive"]
    filters_applied: dict[str, str]     # including defaults
    evidence: list[Evidence]            # table, row count, totals, query id
    recommended_actions: list[str]

async def run_investigation(company_code: str, fiscal_period: str,
                            version: Version = "001") -> InvestigationResult: ...
```

This change:

- removes `start_investigation`, `record_finding`, `get_investigation_summary`, the context variable state, and most of the nudge code;
- makes required inputs a schema rule instead of a prompt instruction, and lets two companies run in parallel;
- fixes a message-order problem. If the model makes two tool calls in one turn, the playbook inserts its own messages between the call and its result ([agent.py:549](../app/core/agent.py#L549)). Claude's API requires all results in the next message;
- lets the UI render findings from typed data rather than from model prose.

Keep `check_data_availability` and `check_ownership` as separate tools for open questions.

**Then shorten the prompts.** The system prompt is about 16,000 characters (roughly 4,000 tokens). Much of it is step-by-step procedure and tool-call examples for work that the code already performs, reinforced with "CRITICAL" and "You MUST". It also contradicts itself: "Do NOT ask the user for confirmation" and "ask for clarification". Current models follow plain instructions well and can do worse with heavy ones.

**Define tool parameters strictly.** Use enums for `version` and `table`, a pattern for `fiscal_period`, and typed filters instead of a free `dict`. Today `YYYYMMM` is explained in prose in several places, and `ownership_check/SKILL.md` describes January as `'01'`, which contradicts `001`. The YAML loader does not support enums or patterns, so tools defined directly as Pydantic models would be simpler.

### Which framework?

After this, `agent.py` is a standard tool loop. I would replace it with LangChain's [`create_agent`](https://docs.langchain.com/oss/python/langchain/middleware/built-in), because you already depend on LangChain and need several providers. It has ready-made middleware for model fallback, retries, call limits, summarisation and human approval. It would also give real token streaming; `text_delta` currently sends the whole answer at once.

---

## 5. RAG: remove it for now

The knowledge base is two files, 3,617 bytes in total, and most of the content is already in `SKILL.md`. For that, the project runs embeddings, pgvector and a separate Ollama service when using Claude. It also causes defects:

- **It breaks Claude on the second message.** Context is added as a system message before every question. `langchain-anthropic` then raises `Received multiple non-consecutive system messages` (reproduced with the locked version).
- **It duplicates itself.** Chunks are stored without stable IDs at every start ([main.py:66](../main.py#L66), [store.py:86](../app/rag/store.py#L86)). After three restarts, the top three results can be the same paragraph.
- **It blocks the server.** Retrieval is a synchronous call inside the async loop ([agent.py:456](../app/core/agent.py#L456)).
- **It has no relevance threshold.** Three chunks are added even to "hello".

Put the unique facts into `SKILL.md`. Bring retrieval back when there is a real corpus, such as resolved tickets, runbooks or data-load documentation, that no longer fits in the prompt. At that point use a `search_knowledge` tool the model calls when needed, with hybrid search, reranking, stable IDs and citations. Resolved tickets would add the most value.

---

## 6. SAP API policy

This is a new external constraint. It is not legal advice, and SAP's position on your setup is not confirmed.

[SAP API Policy v.4.2026a](https://help.sap.com/doc/sap-api-policy/latest/en-US/API_Policy_latest.pdf), section 2.2.2, prohibits API use, except through SAP-endorsed architectures, for:

> "interaction or integration with (semi-) autonomous or generative AI systems that plan, select, or execute sequences of API calls"

SAP's [FAQ v1.3](https://d.dam.sap.com/x/UL9AiqH/SAP_API_Policy_FAQ_v1.3_June.pdf) (Q34 to Q36, Q56) says the restriction targets uncontrolled access, not agentic AI in general. It names these endorsed routes: MCP Gateway in SAP Integration Suite, SAP-provided MCP servers via Joule Studio, and Agent2Agent. For analytical data it names Business Data Cloud with Delta Sharing. Custom MCP servers are allowed if they comply with the policy.

**The open question:** neither document mentions Datasphere database users or direct SQL, which is how Skillian connects. Ask your SAP contact in writing whether read-only SQL through a Datasphere database user, called by an AI assistant, is a documented use.

The design in section 4 should help that conversation. Fixed, parameterised, read-only queries selected by code are easier to defend than an LLM composing its own query sequences. Keep the connector behind a small interface so that the route can change.

---

## 7. Security and data access

- **There is no authentication.** Anyone who can reach the API can chat, list all sessions, continue them and delete them.
- **Everyone shares one technical database user**, so the assistant can show data a person could not see in SAP. Pass the user's identity through and enforce company-code permissions in code, not in the prompt.
- **Any table in the schema can be queried.** `check_data_availability` accepts names that are not in the config; `EMPLOYEE_SALARIES` produced a valid query in my test. The identifier check also permits `"` and `.`, which lets a name break out of its quotes. Allow only configured tables and columns.
- **Bind values as parameters.** The connector already supports this, but both skills build SQL from strings.
- **`debug` defaults to true**, which logs SQL and sampled financial rows. Streaming errors also return raw exception text to the client.

---

## 8. Reliability and observability

- **One HANA connection is shared by four threads.** The driver reports `threadsafety = 1`, meaning connections must not be shared. Use a real pool.
- **A tool timeout does not stop the query.** It continues in its thread and in HANA. Set a statement timeout as well.
- **A database transaction stays open for the whole agent run**, including all LLM calls. With SQLAlchemy's default pool, about 15 simultaneous chats would exhaust it. Load, release, run, then save.
- **Only LLM timeouts are handled.** Other provider errors end the request once the client library's own retries run out. Add a fallback model.
- **Nothing records token usage or cost.** Timing is captured but not exported. Add OpenTelemetry traces for each request, model call and tool call, with model, tokens, prompt version and outcome. The [GenAI conventions](https://github.com/open-telemetry/semantic-conventions-genai) are not stable yet, so keep attribute names in one module.
- **Add thumbs up/down in the UI** and turn poor answers into eval scenarios.
- **Prompt caching is not used.** It is an easy gain on Claude, but at this prompt size the saving is about one cent per call. Do it after the items above.

---

## 9. Reuse: MCP and skills

**MCP.** Exposing `run_investigation`, `check_data_availability` and `check_ownership` as an MCP server would let people use them from the assistant they already have, not only from the Streamlit page. Target the [2026-07-28 specification](https://modelcontextprotocol.io/specification/2026-07-28/changelog), which is stateless and suits a tool that returns everything in one call. Do this after sections 1, 6 and 7, because it widens access.

**Skills.** `SKILL.md` has become an [open standard](https://agentskills.io/specification), and this project is close to it. To conform, directory names must match skill names (`data-investigation`, not `data_investigation`), and `version`, `domain`, `tags` and `connector` move under `metadata`. The standard also loads full instructions only when a skill is needed, while Skillian loads all of them on every call. With three skills that is fine; change it at around ten.

---

## 10. Housekeeping

- `README.md` is empty.
- `docs/archive/` holds about 12,000 lines of old plans. Coding assistants read these as current. Delete them, since git keeps the history.
- `config/sources.yaml` is read by no code, and the Postgres business connector is used only by health checks and shutdown.
- `ruff` reports one unused import in `tests/test_datasphere_connection.py`, and a stray `stop` file is committed at the root.

## What I would not do

- **Multiple agents.** There is one short decision tree. More agents would add cost and failure modes.
- **Free-form text-to-SQL.** It weakens correctness, security and the SAP policy position at once.
- **A better vector database or embedding model.** The corpus is too small to matter.
- **Fine-tuning.** There is no eval set to show that it helped.
- **A hosted agent platform.** You need local and custom models, and the data is financial.

## Suggested order

1. **Make it correct:** items 1 to 3, with a regression test for each row in section 1. Contact SAP (item 4) in parallel.
2. **Make it measurable:** the fixture connector, scenarios and CI (item 5).
3. **Make it simpler:** `run_investigation`, no RAG, shorter prompts (items 6 and 7), checked against the evals.
4. **Make it safe for users:** access control and tracing (items 8 and 9).
5. **Extend it:** `create_agent`, MCP, then new playbooks (items 10 and 11).

New playbooks are where the product value is. "Missing data in one report" is a single use case, and steps 1 to 3 make the next ones much cheaper to add.

## How this was checked

- **Run locally:** the unit tests (200 passed, 24 integration tests deselected), `ruff`, and scripts driving the real agent and skills with a fake connector and scripted model replies. The Claude message errors came from `langchain-anthropic`'s own formatter.
- **From reading the code:** duplicate chunks after restarts, the open transaction and its pool limit, and timeouts that do not cancel queries.
- **Not tested:** live Datasphere, live LLM calls and answer quality. I have no measurements of how well the assistant performs today.
- **External facts** were checked on 2026-12-26. Claude model details come from Anthropic's reference dated 2026-12-10. Prices and dates change, so confirm them before acting.
