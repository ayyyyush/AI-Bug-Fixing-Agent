# DEMO.md — live demo script

A step-by-step script for presenting this project live in an interview.
Pairs with `sample_repo/BUGS.md` and `library_repo/BUGS.md` (the answer
keys for two structurally different fixtures) and `demo.py` (the
one-command runnable version of the sequence below, which now runs bugs
from *both* repos).

## 0. Setup, from a clean clone

```bash
cd resume_version

# 1. Install dependencies
pip install -r requirements.txt

# 2. Add API keys — create a .env file (repo root, one level above
#    resume_version/, or inside resume_version/ — python-dotenv's
#    load_dotenv() searches upward from the calling file, so either works)
#    with:
#      GeminiAPI=your_gemini_api_key_here
#      GroqAPI=your_groq_api_key_here
#    Get a free Gemini key at https://aistudio.google.com/apikey and a free
#    Groq key at https://console.groq.com/keys.

# 3. First-run caveat: sentence-transformers downloads the all-MiniLM-L6-v2
#    embedding model (~90 MB) the first time anything calls agent/retriever.py.
#    Needs internet once; every run after that is fully offline for embeddings.
#    Run this once before the actual demo so the download doesn't happen
#    live, in front of your interviewer:
python -m agent.retriever
```

Sanity-check everything is wired up before you're in front of anyone:

```bash
python -m pytest tests/ -v          # agent's own tests — should be 8 passed
python -m pytest sample_repo/ -v    # fixture 1's seeded bugs — should be 5 failed, 5 passed
python -m pytest library_repo/ -v   # fixture 2's seeded bugs — should be 3 failed, 4 passed
```

## 1. Recommended demo sequence

Four bugs across **two structurally different repos**, chosen for a
specific narrative arc. Showing a second repo — different domain (a
library lending system, not e-commerce), different file layout, different
bug types — is what actually proves the pipeline generalizes rather than
being tuned to one fixture.

**Repo 1 — `sample_repo/` (e-commerce checkout)**, from `sample_repo/BUGS.md`:

| Order | Bug | Why this one |
|---|---|---|
| 1st | **Bug 1 — ZeroDivisionError** (`checkout.py`) | Small, unambiguous, single-line root cause. In our own verification runs this was fixed correctly on the very first attempt every time — a clean way to open with the happy path. |
| 2nd | **Bug 4 — mutable default argument** (`cart.py`) | A genuinely tricky, famous Python gotcha — worth narrating as "this is the kind of bug that trips up junior engineers too" regardless of whether the agent needs one attempt or several. |

**Repo 2 — `library_repo/` (book lending system)**, from `library_repo/BUGS.md`:

| Order | Bug | Why this one |
|---|---|---|
| 3rd | **Bug L1 — wrong boolean operator** (`members.py`) | A pure logic bug (`or` instead of `and`) — no exception at all, just wrong behavior. Good contrast with repo 1's crash-based bugs. |
| 4th | **Bug L2 — IndexError** (`lending.py`) | A different exception type than anything in repo 1, in a completely different file layout — the point being made is "same pipeline, new codebase, zero reconfiguration." |

All four are pre-wired into `demo.py` — running it executes exactly this
sequence, repo 1 first, then repo 2.

**Honesty note on the retry loop**: in our own verification runs (see
`reports/`), Gemini (`gemini-3-flash-preview`) solved *both* of these bugs
correctly on the first attempt — including the mutable-default-argument
one, which is the kind of bug that plausibly could have needed a second
try. LLM output isn't deterministic, so this can vary run to run, but don't
walk in promising your interviewer "watch it fail once and retry" as a
guaranteed beat — walk in knowing the retry mechanism *exists and is
exercised by the same code path regardless of outcome*, and treat a
first-attempt success as the (good) normal case. See "if it succeeds in 1
attempt" below for how to still make the retry mechanism visible either way.

**Important nuance worth knowing before you present**: `agent/tools.py`'s
`run_tests()` runs a target repo's *entire* pytest suite, not just the test
for the one bug you described — which is the structurally correct thing
for a real regression check to do. Both fixtures seed multiple independent
bugs (5 in `sample_repo/`, 3 in `library_repo/`), so demoing just one of
them against a repo as-is would make even a perfect patch look like a
failure, because the *other* unrelated bugs are still red. `demo.py`
handles this for both repos by resetting every other module file to its
known-correct form before each demo bug runs (see the comment at the top
of `demo.py`), so the only failing test(s) the agent ever sees belong to
the bug actually being demoed. If you ever run the agent by hand (via the
API or `python -m agent.loop`) directly against either repo unmodified
with only one bug description, expect the run to report "failed" even for
a correct patch — that's `run_tests()` correctly catching that the *other*
unrelated tests are still broken, not a bug in the agent.

## 2. Step-by-step script

### Step A — show the fixture and the bug (30 seconds)

Open `sample_repo/checkout.py` and `sample_repo/BUGS.md` side by side.

**Say**: "This is a small e-commerce checkout module with five seeded bugs
of different types — a ZeroDivisionError, an off-by-one, a wrong comparison
operator, a mutable default argument, and a KeyError. `BUGS.md` is my
answer key. Let's start with the ZeroDivisionError."

### Step B — run the standalone retriever (terminal)

```bash
python -m agent.retriever sample_repo "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total."
```

**What to show**: the terminal output — chunk count indexed, and the
ranked list of top matches with distances.

**What to say**: "This is the RAG half of the pipeline — every function and
class is AST-chunked, not split by line count, so each retrieved chunk is a
complete, coherent unit of code. It's embedded locally with
sentence-transformers and stored in ChromaDB, so this retrieval step costs
nothing and needs no network call. Notice `calculate_average_item_price`
ranks first even though the word 'ZeroDivisionError' never appears in the
code — that's semantic similarity, not keyword matching."

### Step C — run the full resolution via Swagger UI, not the terminal

```bash
uvicorn main:app --reload
```

Open `http://127.0.0.1:8000/docs`.

**What to show in Swagger UI**: expand `POST /resolve-issue`, click "Try it
out", paste:

```json
{
  "repo_path": "sample_repo",
  "bug_description": "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total.",
  "max_retries": 2
}
```

Click Execute and let it run (roughly 10–60 seconds depending on the LLM
provider's response time).

**What to say while it runs**: "This is the REST layer — a FastAPI app
wrapping the whole pipeline, with an interactive Swagger UI generated
automatically from the route definitions. Behind this call: retrieval,
then a ReAct loop — Thought, Action, Observation — that asks an LLM for a
patch, writes it through an enforced guardrails layer, and runs the real
test suite. If tests fail, the failure output feeds back into the next LLM
call, up to a hard retry cap."

**What to show after it returns**: the JSON response body in Swagger —
point at `status`, `attempts`, and `final_patch`.

### Step D — open the saved report file

```bash
# copy the run_id from the previous response, or from reports/
```

Open `reports/<run_id>.json` in an editor (not the terminal — this is where
a file viewer with JSON folding earns its keep).

**What to say**: "Every run leaves a durable artifact — the full
Thought/Action/Observation history, not just the final result. This is
what makes the ReAct claim demonstrable instead of just described: you can
see exactly which tool was called at each step and why."

Point out, in the `history` array: the `retrieve_context` action, the
`read_file` action (call out that it reads the *full* current file, not
just the retrieved fragment — this is what stops the LLM from
hallucinating away unrelated functions when it rewrites a file), the
`write_patch` action, and the `run_tests` action.

### Step E — the mutable-default bug, back in the terminal, narrated live

```bash
python demo.py
```

This runs **all four** demo bugs end-to-end, `sample_repo/` first, then
`library_repo/`, with readable console narration at every stage —
retrieval hits, the plan, the patch, the test result, and any retry. Let
bug 1 (ZeroDivisionError) scroll past quickly — you've already shown it in
detail in Steps B–D — and slow down for bug 4.

**What to say going into bug 4**: "This one's the classic Python mutable
default argument gotcha — `def add_item(cart, product_id, seen=[])`. The
default list is created once, at function-definition time, and silently
shared across every call that doesn't pass its own. This is exactly the
kind of bug where the first fix attempt can be incomplete, so watch the
attempt count."

**If it takes 2+ attempts** (point at the terminal): "Attempt 1 failed —
here's the actual pytest failure output that got fed back into attempt 2
as new context. This is the retry loop actually reasoning from evidence,
not just blindly resubmitting the same prompt."

**If it succeeds in 1 attempt** (the more likely outcome based on our own
rehearsals): say so plainly — "nailed it in one shot; LLM output isn't
deterministic so this varies run to run" — and, if you want the retry
mechanism visible anyway, open `agent/planner_agent.py::run_react_loop` and
walk through the `while budget.can_retry(): ... last_failure = test_output`
loop directly: "this is the exact code that would have run again with the
failure output injected into the next prompt, had this attempt failed —
same mechanism, this run just didn't need it." That's a legitimate way to
demonstrate a mechanism exists without needing to catch it in the act.

### Step F — the second repo: same pipeline, different codebase

Let `demo.py` keep running straight into `library_repo/` — no separate
command needed, it's the same process.

**What to say as it transitions**: "Now watch this — same pipeline, same
code, but I'm pointing it at a completely different repo: a library
lending system instead of e-commerce, different file layout, and bugs of
types that don't even appear in the first repo. Nothing about
`agent/retriever.py`, `planner_agent.py`, or `guardrails.py` knows or
cares which repo it's looking at."

**On bug L1 (wrong boolean operator)**: "This one isn't even a crash — it's
a pure logic bug, `or` where it should say `and`. There's no traceback to
retrieve on; the retriever has to match on the *described behavior*
('members with unpaid fines can still borrow') against code semantics, not
an error message."

**On bug L2 (IndexError)**: "New file, new function, new exception type,
and it's still finding and fixing it the same way."

**Why this matters for the resume claim**: "repo-aware" and "generalizes
to arbitrary codebases" are easy to write and easy to fake with one
cherry-picked example. Two structurally unrelated fixtures, patched by the
same unmodified pipeline in the same run, is the actual evidence for that
claim.

### Step G — guardrails, as a security story, not a compliance checkbox

```bash
python -m agent.guardrails
```

**What to say**: "This is the part of the pipeline I'd point to if you
asked about AI safety. Every patch write goes through this layer: the
target path must resolve inside the whitelisted repo — so a hallucinated
or malicious file path can't escape it — and the code must parse as valid
Python via `ast.parse()` before a single byte hits disk. There's also a
hard retry cap that's clamped server-side regardless of what a caller
requests, a wall-clock timeout, and the test subprocess runs with an
explicit timeout and `shell=False` — so a broken patch can't hang the
process, and a crafted repo path can't become a shell injection."

See `ARCHITECTURE.md` §5 if asked to go deeper on any one of these.

## 3. Talking points, mapped to resume bullets

| Resume bullet | Where to point |
|---|---|
| RAG pipelines (embeddings, chunking, retrieval) | Step B — `agent/retriever.py`, AST chunking, local embeddings, ChromaDB |
| AI agents with tool orchestration | Step D's report — named tools (`retrieve_context`, `read_file`, `write_patch`, `run_tests`) called through the `TOOLS` dict, not ad-hoc function calls |
| AI safety / guardrails | Step G — enforced path whitelist, AST validation, retry cap, timeouts, no `shell=True` |
| REST API development | Step C — FastAPI, Swagger UI, Pydantic request models |
| Python + DSA fundamentals | AST tree walking in `retriever.py`, regex-based structured parsing in `planner_agent.py` |
| Generalizes to arbitrary codebases, not one hardcoded repo | Step F — same unmodified pipeline resolving bugs in a second, structurally unrelated fixture in the same run |

## 4. Common failure points and fallbacks

| Failure | Likely cause | Fallback move |
|---|---|---|
| Gemini call errors out immediately | Free-tier daily quota exhausted, or the model name has changed/retired | The pipeline already falls back to Groq automatically (`call_llm` in `planner_agent.py`) — narrate this as it happens rather than treating it as a failure: "there's the fallback kicking in, Groq's picking this up now." |
| Both providers fail | Both quotas exhausted, or no internet | Fall back to a **pre-recorded report**: keep one `reports/*.json` from a prior successful rehearsal run and walk through Step D using that file instead of a live call. Say plainly that this is a saved run, not a live one — don't misrepresent it. |
| A live run needs more than 2 attempts and still fails | The bug description was ambiguous, or the model genuinely struggled | This is honest, real behavior of an LLM-driven system — don't hide it. Point at the `history` in the report and narrate *why* it failed (e.g. "it kept fixing the wrong file") — that's a legitimate, even interesting, thing to discuss about agent reliability. |
| `sentence-transformers` tries to download the model live during the demo | You skipped the Step 0 warm-up run | Explain the caveat once ("first run downloads a small local model, cached from here on") and move on — or if there's no internet at all in the room, `python -m agent.retriever` should have already been run once beforehand per §0. |
| Bug 4 succeeds in 1 attempt instead of showing a visible retry | LLM responses are not deterministic — this is expected, not a bug, and was in fact the outcome in our own verification runs | See Step E's "if it succeeds in 1 attempt" guidance — walk through `run_react_loop`'s retry code directly instead of waiting for a live retry to happen. |
| Demoing a bug directly against either repo unmodified (not via `demo.py`) always reports "failed" | `run_tests()` checks the *whole* suite, and both fixtures have multiple independent seeded bugs — see §1's "important nuance" | Use `demo.py`, which isolates one bug at a time in both repos, for any live run. If asked why, this is itself a good answer: it shows you understand the tool's actual test-execution semantics, not just its happy path. |
