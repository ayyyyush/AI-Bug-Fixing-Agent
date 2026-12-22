# ARCHITECTURE.md

This is the deep-dive companion to `README.md`. Read this if you need to
explain, defend, or extend any specific part of the system — not just run
it. It assumes no prior context.

## 1. End-to-end flow, in prose

A caller (a human via Swagger UI, an HTTP client, or the `python -m
agent.loop` CLI) provides two things: a `repo_path` pointing at a target
Python codebase, and a `bug_description` written in plain English.

1. The target repo is indexed: every `.py` file is parsed with Python's
   `ast` module, split into one chunk per top-level function/class, embedded
   locally with a sentence-transformers model, and stored in a persistent
   ChromaDB collection.
2. The bug description is embedded the same way and used to query that
   collection for the top-k most relevant code chunks.
3. The full current contents of every file those chunks live in is read
   from disk (not just the chunk fragments — see §4 for why).
4. An LLM (Gemini, falling back to Groq) is given the bug description, the
   retrieved symbols, and those full file contents, and asked to return a
   structured `PLAN` / `FILE` / `CODE` response.
5. That response is parsed, and the proposed patch is written to disk —
   but only after passing the guardrails layer (§5): the target path must
   resolve inside the whitelisted repo, and the code must parse as valid
   Python.
6. The repo's test suite is run via `pytest` in a subprocess.
7. If tests pass, the run ends in success. If they fail, the test output is
   fed back into the next LLM call as new context, and steps 4–6 repeat —
   this is the ReAct loop (§4) — until tests pass or a retry/timeout budget
   (also enforced by guardrails) is exhausted.
8. Every run's full step-by-step history, final status, and patch (if any)
   is written to a JSON report under `reports/`.

## 2. Diagram

```
                    bug_description (natural language) + repo_path
                                       │
                                       ▼
        ┌───────────────────────────────────────────────────────────┐
        │ agent/retriever.py                                        │
        │  index_repo(repo_path)                                    │
        │    walk *.py → ast.walk() → one chunk per Function/Class  │
        │    def/class → embed (all-MiniLM-L6-v2) → ChromaDB.add()  │
        │  retrieve_context(bug_description, top_k=3)                │
        │    embed(bug_description) → ChromaDB.query() → top-k       │
        └───────────────────────────┬───────────────────────────────┘
                                     │ [{file_path, symbol_name, code, distance}, ...]
                                     ▼
        ┌───────────────────────────────────────────────────────────┐
        │ agent/planner_agent.py :: run_react_loop()                 │
        │                                                             │
        │   read_file() every unique file_path from context  ───┐    │
        │                                                        │    │
        │   ┌────────────────────── loop ─────────────────────┐ │    │
        │   │  THOUGHT: decide next move (first try, or retry  │◀┘    │
        │   │           with the last test failure as context) │      │
        │   │       │                                          │      │
        │   │       ▼                                          │      │
        │   │  ACTION: call_llm(prompt) -> PLAN/FILE/CODE       │      │
        │   │       │                                          │      │
        │   │       ▼                                          │      │
        │   │  ACTION: TOOLS["write_patch"](file, code, repo)   │      │
        │   │       │        (guardrails gate — see §5)         │      │
        │   │       ▼                                          │      │
        │   │  ACTION: TOOLS["run_tests"](repo_path)            │      │
        │   │       │                                          │      │
        │   │       ▼                                          │      │
        │   │  OBSERVATION: pass -> break, success              │      │
        │   │                fail -> loop, feeding failure back │──────┘
        │   └───────────────────────────────────────────────────┘
        │        bounded by agent/guardrails.py::RunBudget            │
        │        (max attempts + wall-clock timeout)                  │
        └───────────────────────────┬───────────────────────────────┘
                                     │ {status, attempts, final_patch, history}
                                     ▼
        ┌───────────────────────────────────────────────────────────┐
        │ agent/loop.py :: resolve_issue()                            │
        │   orchestrates the above, stamps a run_id + elapsed time,  │
        │   writes reports/{run_id}.json                              │
        └───────────────────────────┬───────────────────────────────┘
                                     │
                                     ▼
        ┌───────────────────────────────────────────────────────────┐
        │ main.py (FastAPI)                                          │
        │   POST /index-repo   POST /resolve-issue   GET /report/{id}│
        └───────────────────────────────────────────────────────────┘
```

## 3. Every file in `agent/` and `main.py`

### `agent/retriever.py` — the RAG layer

**Purpose**: turn a target repo into a searchable index of code chunks, and
turn a bug description into the code most likely relevant to it.

**Key functions**:
- `get_embedder()` / `get_client()` — lazily-constructed module-level
  singletons for the sentence-transformers model and the ChromaDB
  `PersistentClient`, so the (relatively slow) model load and DB connection
  happen once per process, not once per call.
- `extract_chunks(file_path)` — parses one file with `ast.parse`, walks the
  tree, and returns one dict per `FunctionDef`/`AsyncFunctionDef`/`ClassDef`
  node with its source slice (via `lineno`/`end_lineno`) and metadata.
- `index_repo(repo_path)` — drops and rebuilds the ChromaDB collection from
  every `.py` file under `repo_path`, embedding all chunks in one batch call.
- `retrieve_context(bug_description, top_k)` — embeds the query and returns
  the top-k nearest chunks with their metadata and distance.

**Called by**: `agent/tools.py` (wraps `retrieve_context` as a named tool),
`agent/loop.py` (calls `index_repo` before every run), `main.py` (calls
`index_repo` directly for `POST /index-repo`), `tests/test_agent.py`.

**Calls**: `chromadb`, `sentence_transformers`, and the stdlib `ast`.

**Why its own module**: it's the only place that knows about embeddings or
ChromaDB. Nothing else in the codebase imports `chromadb` or
`sentence_transformers` directly — if the vector store or embedding model
were swapped out, this is the only file that would need to change.

### `agent/guardrails.py` — the safety layer

**Purpose**: the single, auditable boundary between "the LLM said to do X"
and "X actually happens to the filesystem or the retry loop." See §5 for
the full security-boundary breakdown.

**Key functions/classes**:
- `is_path_within_repo(path, repo_root)` — path-whitelist check.
- `validate_syntax(code)` — wraps `ast.parse` as a boolean validity check.
- `validate_and_write_patch(path, new_code, repo_root)` — the only function
  in the whole codebase that writes an LLM-authored patch to disk; runs
  both checks above before doing so.
- `RunBudget` — tracks attempt count and wall-clock elapsed time; its
  `max_retries` is clamped with `min(max_retries, MAX_RETRIES)` in
  `__init__`, so the hard cap holds regardless of what a caller (API request
  or CLI argument) asks for.

**Called by**: `agent/tools.py` (`write_patch` wraps
`validate_and_write_patch`), `agent/loop.py` and `agent/planner_agent.py`
(construct and consume `RunBudget`), `tests/test_agent.py` (tests all of
the above directly).

**Calls**: only the stdlib (`ast`, `os`, `time`) — deliberately zero
dependencies on any other file in this project.

**Why its own module**: it is intentionally the one file with no
dependencies on the rest of the agent, so every write path and every retry
decision can be reasoned about — and unit-tested — in complete isolation
from the LLM, the retriever, or FastAPI. Merging it into `tools.py` would
make "can this write actually happen" depend on reading orchestration code
to answer.

### `agent/tools.py` — the named tool registry

**Purpose**: the explicit, callable action surface the ReAct loop is
allowed to use — this is what makes "agent with tool orchestration" a
concrete, inspectable fact about the code rather than a description of an
LLM call wrapped in a function.

**Key items**:
- `retrieve_context(query, top_k)` — thin wrapper over
  `retriever.retrieve_context`.
- `read_file(path)` — plain file read.
- `write_patch(path, new_code, repo_root)` — thin wrapper over
  `guardrails.validate_and_write_patch`; this indirection is what makes "an
  LLM patch is never written directly" a structural guarantee rather than a
  convention every caller has to remember.
- `run_tests(repo_path, timeout)` — runs `sys.executable -m pytest
  <repo_path> -v` via `subprocess.run` with an explicit `timeout=` and
  `shell=False`.
- `TOOLS` — a `dict[str, Callable]` mapping tool name to function, looked
  up by name inside the ReAct loop.

**Called by**: `agent/planner_agent.py`'s `run_react_loop`, which looks up
every tool through `TOOLS[...]` rather than calling these functions
directly by name.

**Calls**: `agent.retriever`, `agent.guardrails`, and the stdlib
`subprocess`.

**Why its own module**: it's the seam between "what the agent is allowed to
do" (this file) and "how the loop decides what to do next" (`planner_agent.py`).
Keeping tools as a lookup table rather than inlining these calls into the
loop is what would let a future version add a new tool (e.g. `git diff`) or
swap an implementation without touching the loop's control flow at all.

### `agent/planner_agent.py` — the ReAct loop and LLM integration

**Purpose**: everything about turning "a bug description + some code" into
"an LLM-proposed patch, applied and tested, possibly more than once."

**Key items**:
- `_get_gemini_client()` / `_get_groq_client()` — lazy singleton clients,
  each constructed with an explicit request timeout (`LLM_CALL_TIMEOUT_SECONDS`).
- `call_llm(prompt)` — tries every model in `GEMINI_MODELS` in order, then
  falls back to Groq's `GROQ_MODEL`; returns `{"text", "provider", "model"}`
  or raises only if every attempt across both providers failed.
- `PATCH_PROMPT_TEMPLATE` / `build_prompt(...)` — the structured prompt
  format, including the full current file contents of every retrieved file
  and (on a retry) the previous attempt's test failure.
- `parse_structured_response(text)` — regex-based parser for the
  `PLAN:`/`FILE:`/`CODE:` sections, tolerant of stray markdown formatting.
- `run_react_loop(repo_path, bug_description, budget)` — the loop itself:
  retrieve → read full files → while `budget.can_retry()`: ask the LLM,
  parse, write (guardrail-gated), test, and either stop on success or feed
  the failure back and retry.

**Called by**: `agent/loop.py`'s `resolve_issue`.

**Calls**: `agent.guardrails.RunBudget`, `agent.tools.TOOLS`, the
`google-genai` and `groq` SDKs, `python-dotenv`.

**Why its own module**: this is the only file that knows an LLM exists.
Everything above it (`loop.py`, `main.py`) only ever sees "run the loop,
get back a status and a history" — none of them need to know or care which
provider answered, what the prompt looked like, or how the response was
parsed. Separating this from `loop.py` also means the single-attempt-cycle
logic doesn't get tangled with run-level bookkeeping (run IDs, timing,
report serialization), which is `loop.py`'s job alone.

### `agent/loop.py` — the run orchestrator

**Purpose**: the one function every entry point (API, CLI, `demo.py`) calls
to actually resolve an issue end-to-end and get a durable artifact out of it.

**Key items**:
- `resolve_issue(repo_path, bug_description, max_retries)` — generates a
  `run_id`, re-indexes the repo, builds a `RunBudget`, calls
  `run_react_loop`, assembles a report dict, writes it to
  `reports/{run_id}.json`, and returns it (with `report_path` attached).

**Called by**: `main.py`'s `POST /resolve-issue`, `demo.py`, and directly
via `python -m agent.loop` from the command line.

**Calls**: `agent.retriever.index_repo`, `agent.guardrails` (`RunBudget`,
`WALL_CLOCK_TIMEOUT_SECONDS`), `agent.planner_agent.run_react_loop`.

**Why its own module**: it's the thing that makes the FastAPI layer and the
CLI layer identical in behavior — both just call `resolve_issue` and get
back the same dict. If report-writing logic lived inside `planner_agent.py`
instead, every future caller of the ReAct loop that didn't want a report
file (e.g. a hypothetical batch mode) would have no way to opt out.

### `main.py` — the REST wrapper

**Purpose**: expose the pipeline over HTTP with zero business logic of its
own.

**Key items**:
- `IndexRepoRequest` / `ResolveIssueRequest` — Pydantic request models.
- `POST /index-repo` → `agent.retriever.index_repo`.
- `POST /resolve-issue` → `agent.loop.resolve_issue`.
- `GET /report/{run_id}` → reads `reports/{run_id}.json` directly off disk.

**Called by**: `uvicorn`, and through it, HTTP clients / the Swagger UI.

**Calls**: `agent.retriever`, `agent.loop`.

**Why its own module**: keeping every route a one-line delegation to an
already-independently-runnable function is what makes the "every module
runnable/testable standalone" property (see README) actually true — the API
layer is optional scaffolding around a pipeline that works completely fine
without it.

## 4. The ReAct loop, worked example (simulated)

This section is a constructed illustration, not a literal transcript of one
specific run — real LLM responses vary run to run. It uses **Bug 2 from
`sample_repo/BUGS.md`** (the off-by-one in `discounts.py::get_discount_rate`)
because it's a good example of a bug an LLM can plausibly misdiagnose on the
first attempt.

Bug description fed in:
> "A customer who spends $150 only gets a 10% discount instead of the 20%
> top-tier discount they should qualify for."

**Retrieval** (`agent/retriever.py::retrieve_context`) returns
`get_discount_rate` in `discounts.py` as the top hit, plus a couple of
nearby chunks (e.g. `checkout` in `checkout.py`, since it calls
`get_discount_rate`).

**Read full files** (`agent/tools.py::read_file`) pulls the complete,
current contents of `discounts.py` (and any other file retrieval pointed
at) so the LLM edits real content instead of reconstructing a file from a
fragment.

```
THOUGHT      Attempt 1: ask the LLM for a patch.
ACTION       call_llm(prompt)  -- prompt includes the bug description,
             the full discounts.py source, and the DISCOUNT_TIERS list
OBSERVATION  LLM returns:
               PLAN: Widen the top discount tier's threshold so a $150
                     spend clearly qualifies for it.
               FILE: discounts.py
               CODE: DISCOUNT_TIERS = [(10, 0.05), (50, 0.10), (80, 0.20)]
                     ... (loop body unchanged, still `range(len(...) - 1)`)
ACTION       write_patch(discounts.py, <new code>, repo_root)
OBSERVATION  Guardrails: valid Python, path in-repo -> written to disk.
ACTION       run_tests(repo_path)
OBSERVATION  Tests failed. test_get_discount_rate_top_tier still fails:
               assert get_discount_rate(150) == 0.20
               AssertionError: assert 0.1 == 0.2
             (lowering the threshold didn't help -- the loop still never
              reaches the last tier, so the misdiagnosis is visible
              directly in the failure output)
----  attempt 1 result: tests_failed  ----

THOUGHT      Attempt 2: ask the LLM for a patch. Feeding back the
             previous test failure.
ACTION       call_llm(prompt)  -- prompt now also includes the attempt 1
             test failure output verbatim
OBSERVATION  LLM returns:
               PLAN: The loop stops one iteration early
                     (range(len(DISCOUNT_TIERS) - 1)), so the highest
                     tier is never evaluated. Iterate over the full range.
               FILE: discounts.py
               CODE: for i in range(len(DISCOUNT_TIERS)):
                         ...
ACTION       write_patch(discounts.py, <new code>, repo_root)
OBSERVATION  Guardrails: valid Python, path in-repo -> written to disk.
ACTION       run_tests(repo_path)
OBSERVATION  Tests passed.
----  attempt 2 result: tests_passed  ----

status = success, attempts = 2
```

The mechanism that makes attempt 2 better than blindly retrying attempt 1
is `build_prompt`'s `last_failure` parameter: the *actual pytest output* —
not just "try again" — becomes part of attempt 2's prompt, so the model is
reasoning from concrete evidence about what its own previous fix failed to
address.

## 5. Guardrails as a security boundary

Each check in `agent/guardrails.py` exists to close one specific failure
mode. "What could go wrong without it" is answered concretely below, not
just asserted.

### Path whitelist (`is_path_within_repo`)

**Prevents**: the LLM's `FILE:` field — which is model-generated text, not
a validated identifier — being used as a raw filesystem path.

**Without it**: nothing would stop a bug description, a poisoned retrieved
code comment, or a plain hallucination from producing `FILE:
../../../../Windows/System32/drivers/etc/hosts` (or, on the API, a caller
supplying a `repo_path` and a model wandering outside it) and having that
path written to directly. The check makes "the target repo" a real,
enforced boundary instead of a documented assumption.

### AST syntax validation (`validate_syntax` / `ast.parse`)

**Prevents**: a syntactically broken LLM completion — truncated output, a
stray markdown fence, a mid-generation cutoff — from ever touching disk.

**Without it**: a broken write leaves the target repo un-importable. Every
subsequent test run — for this bug and for any other, unrelated bug fixed
later in the same repo — fails with a `SyntaxError` instead of a clean,
attributable assertion failure, and there's no structural signal telling
the loop "the patch itself was invalid," so it would look identical to a
legitimately-failed fix.

### Hard retry cap (`RunBudget.max_retries`, clamped to `MAX_RETRIES = 3`)

**Prevents**: unbounded retries, regardless of what a caller asks for —
`min(max_retries, MAX_RETRIES)` in `RunBudget.__init__` means an API
request body with `"max_retries": 999` still only gets 3 attempts.

**Without it**: a persistently-wrong LLM (or a bug description that's
simply unfixable, e.g. it describes intended behavior) would retry forever.
Since each attempt is a real network call to a rate-limited free-tier API,
an unbounded loop would also exhaust the daily quota on a single stuck run.

### Wall-clock timeout (`RunBudget.timeout_seconds`)

**Prevents**: the retry-count cap alone doesn't bound *time* — three
attempts that each hang for an hour is still an unbounded wait.

**Without it**: a slow or degraded LLM provider response, even one that
eventually returns, could keep a "bounded" 3-attempt run running
indefinitely in wall-clock terms. The timeout is checked between attempts
via `can_retry()`, and each LLM call additionally carries its own
client-side timeout (`LLM_CALL_TIMEOUT_SECONDS` in `planner_agent.py`) so a
single hung request can't itself outlast the run's overall budget.

### Subprocess timeout + never `shell=True` (`agent/tools.py::run_tests`)

**Prevents two distinct things**:

1. **Hung test runs**: an LLM-generated patch that introduces an infinite
   loop would hang the `pytest` subprocess forever with no `timeout=`.
   `subprocess.run(..., timeout=TEST_TIMEOUT_SECONDS)` turns that into a
   clean, catchable `TimeoutExpired` instead of a wedged process.
2. **Shell injection**: `repo_path` is caller-controlled (it comes straight
   from the API request body in `main.py`). If `run_tests` built a shell
   command string and ran it with `shell=True`, a `repo_path` containing
   shell metacharacters (`; rm -rf ...`, backticks, `$(...)`) would be
   interpreted by the shell instead of treated as a literal path. Passing
   an argument list with `shell=False` (the default used here) means the
   OS never invokes a shell to parse that string at all — there is no
   injection surface to close because there is no shell in the loop.
