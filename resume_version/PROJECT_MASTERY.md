# PROJECT_MASTERY.md — Study Guide for "Adaptive Repo-Aware AI Agent"

> This document is written for **you**, the builder, to learn — not for another
> developer. Every claim below is checked against the actual code in
> `resume_version/` as it exists today. Where the code and the README/ARCHITECTURE
> docs disagree, that is called out explicitly. Where something can't be verified
> from the code, it says so instead of guessing.

---

# PART 1 — PROJECT IN ONE PAGE

### 1. What problem does this project solve?
Fixing a bug in an unfamiliar codebase normally requires a human to: read the bug
report, search the codebase for the relevant code, understand it, write a fix,
run the tests, and iterate if the fix didn't work. This project automates that
entire loop for **Python bugs with an existing pytest test suite**: you give it
a plain-English bug description and a path to a repo, and it finds the relevant
code, asks an LLM to write a patch, applies it safely, runs the tests, and
retries with the failure feedback if the first attempt didn't work.

### 2. What does the system do?
It is a **repo-aware, self-correcting bug-fixing agent** exposed as a REST API
(`main.py`, FastAPI). Given a repo path and a bug description, it:
1. Indexes the repo's Python source into a searchable vector store.
2. Retrieves the code most semantically related to the bug description.
3. Asks an LLM (Gemini, falling back to Groq) to produce a patch.
4. Validates and writes that patch under an enforced safety layer.
5. Runs the repo's real pytest suite.
6. If tests fail, feeds the failure output back into another LLM call and
   retries, up to a hard cap — this retry mechanism is the project's **ReAct**
   loop (Thought → Action → Observation).
7. Persists a full JSON report of everything that happened.

### 3. Input
- `repo_path` — a filesystem path to a target Python repository (e.g.
  `sample_repo/`, `library_repo/`, or in principle any local repo with a pytest
  suite).
- `bug_description` — a natural-language sentence describing the bug (not a
  stack trace, not code — see `sample_repo/BUGS.md` for real examples like
  *"Checking out with an empty cart crashes with a ZeroDivisionError..."*).
- `max_retries` — optional integer, defaults to `2`, hard-capped at `3`
  regardless of what's requested (`agent/guardrails.py::RunBudget`).

### 4. Processing
AST-based code chunking → local embedding → ChromaDB vector search → full-file
read of retrieved files → LLM prompt construction → LLM call (with provider
fallback) → structured response parsing → guardrail-gated file write → pytest
subprocess run → (on failure) retry with the failure fed back into the next
prompt, up to the retry/timeout budget.

### 5. Output
A Python dict (also written to `reports/{run_id}.json` and returned as the
`POST /resolve-issue` HTTP response) containing: `run_id`, `status`
(`"success"` or `"failed"`), `attempts`, `final_patch` (the file and code that
fixed it, or `null`), and a full `history` array of every Thought/Action/
Observation step taken.

### 6. Main technologies
Python 3, FastAPI + Uvicorn (REST API), Pydantic (request validation),
`ast` (stdlib — code chunking and patch-syntax validation), `sentence-transformers`
(local embeddings, model `all-MiniLM-L6-v2`), ChromaDB (local persistent vector
database), Google Gemini via `google-genai` SDK (primary LLM), Groq via `groq`
SDK (fallback LLM), `python-dotenv` (env vars), `pytest` + `subprocess` (test
execution), `re` (structured LLM-response parsing).

### 7. One-paragraph architecture
The system is five small, independently-runnable modules under `agent/`, each
with exactly one job, wired together by `agent/loop.py::resolve_issue()` and
exposed over HTTP by `main.py`. `agent/retriever.py` is the only file that
knows about embeddings or ChromaDB — it turns source files into AST-chunked,
embedded, searchable records, and turns a bug description into the top-k most
relevant chunks. `agent/tools.py` exposes four explicitly named functions
(`retrieve_context`, `read_file`, `write_patch`, `run_tests`) as a `TOOLS`
dict — this is the agent's entire action surface. `agent/guardrails.py` is the
single, dependency-free safety boundary: it is the *only* code path that is
allowed to write an LLM-generated patch to disk, and it also owns the
retry/timeout budget (`RunBudget`). `agent/planner_agent.py` is the only file
that knows an LLM exists — it builds prompts, calls Gemini/Groq with fallback,
parses the structured response, and runs the ReAct loop
(`run_react_loop`) that ties retrieval, LLM calls, guardrail-gated writes, and
test runs together, retrying with real test failure output as new context.
`agent/loop.py::resolve_issue()` is the single entry point every caller
(FastAPI, `demo.py`, the CLI) uses, and it is responsible for indexing the repo
fresh, running the loop, and writing the durable JSON report.

### 8. Simple end-to-end diagram

```
User (HTTP POST /resolve-issue, or `python -m agent.loop`)
 ↓
{ repo_path, bug_description, max_retries }
 ↓
agent/retriever.py :: index_repo()          -- AST-chunk every .py file, embed, store in ChromaDB
 ↓
agent/retriever.py :: retrieve_context()    -- embed bug_description, top-k vector search
 ↓
agent/planner_agent.py :: run_react_loop()  -- read full files -> build prompt -> call_llm()
 ↓                                              (Gemini, falls back to Groq)
agent/guardrails.py :: validate_and_write_patch()  -- path whitelist + ast.parse() check
 ↓
agent/tools.py :: run_tests()               -- subprocess pytest run
 ↓
 pass? -----------------------------> status = "success"
 fail? -> feed failure back into next prompt, retry (up to RunBudget cap)
 ↓
agent/loop.py :: resolve_issue()            -- writes reports/{run_id}.json
 ↓
Final Result (JSON: status, attempts, final_patch, full history)
```

### "30-second explanation" (memorize this)
"I built an autonomous bug-fixing agent. You give it a repo and a plain-English
bug description; it uses a RAG pipeline — AST-based code chunking, local
embeddings, ChromaDB — to find the relevant code, asks an LLM to generate a
patch, writes it through an enforced safety layer that validates the path and
the syntax, runs the real test suite, and if it fails, feeds the failure back
into the next LLM call and retries — that's a ReAct loop. It's wrapped in a
FastAPI REST API and every run produces a full JSON audit trail."

### "2-minute explanation"
"The core idea is: instead of a human manually finding the buggy code and
writing a fix, this agent does the whole loop itself, safely. First, it
indexes a target repository by parsing every Python file with Python's own
`ast` module and splitting it into one chunk per function or class — that's
more meaningful than splitting every N lines because it guarantees each chunk
is a complete, self-contained unit of code. Each chunk gets turned into a
vector embedding locally, using a small sentence-transformers model, and
stored in ChromaDB, a local vector database — no network calls, no cost, for
this part. When you describe a bug in plain English, that description gets
embedded the same way and used to search for the most semantically similar
code — not keyword matching, meaning matching. Once it has candidate chunks,
it reads the *full* current file each chunk came from, not just the fragment,
so the LLM edits real, complete code. It builds a structured prompt — the bug,
the relevant code, the full files — and calls Gemini first, falling back to
another Gemini model, then to Groq if Gemini is unavailable; this is a real
provider fallback chain, not just a plan. The LLM has to respond in a strict
PLAN/FILE/CODE format, which gets parsed and, critically, never trusted
blindly: a guardrails module checks the target file path can't escape the
repo and that the code is syntactically valid Python *before* anything
touches disk. Then the actual pytest suite runs in a subprocess with a
timeout and no shell. If it fails, the real failure output — not just
'try again' — becomes part of the next prompt, and the whole cycle repeats;
that's the ReAct loop, Thought-Action-Observation, bounded by a hard retry cap
and a wall-clock timeout so a broken bug description or a stuck LLM can't run
forever. Every single run — success or failure — writes a full JSON report of
every step, so nothing about what the agent did is a black box. The whole
thing is wrapped in a FastAPI REST API with automatic Swagger docs."

---

# PART 2 — ABSOLUTE BEGINNER CONCEPTS

Every concept below is actually used in this project — confirmed by reading
the code, not assumed from the README.

### Concept: LLM

**Simple definition:**
A Large Language Model is a program trained on huge amounts of text that,
given some input text, predicts and generates the most plausible continuation
of it — including things like writing code, explaining a bug, or following an
instruction.

**Simple analogy:**
A extremely well-read assistant who has read a huge fraction of all public
code and text and, when you describe a problem, writes out what a very
competent engineer's response would plausibly look like — without actually
"running" the code in its head.

**Why it matters in general:**
LLMs let software give useful, flexible responses to open-ended natural
language input (like a bug description) instead of only handling rigid,
pre-programmed cases.

**How it is used in THIS project:**
`agent/planner_agent.py::call_llm()` (lines 63-93) sends a constructed prompt
to Gemini or Groq and gets back text that is parsed into a plan, a file path,
and code.

**Example from THIS project:**
The bug description *"Checking out with an empty cart crashes with a
ZeroDivisionError..."* plus the full contents of `checkout.py` are sent to
Gemini; it returns a `PLAN`/`FILE`/`CODE` block proposing the fix.

**What I should say in a presentation:**
"The LLM is the component that actually writes the code fix — everything
else in the pipeline exists to get it the right context and to check its
output before trusting it."

**Likely interviewer question:**
1. Which LLM(s) do you use and why two?
2. Do you fine-tune the model?
3. How do you make the LLM's output structured/parseable?

**Short answer:**
1. Gemini primary, Groq fallback — both have usable free tiers (see Concept:
   model fallback).
2. No — `LIBRARIES.md`/code confirm no fine-tuning; it's prompt-only.
3. A strict `PLAN:`/`FILE:`/`CODE:` template plus a regex parser
   (`parse_structured_response`).

---

### Concept: Generative AI

**Simple definition:**
Generative AI is the broader category of AI systems that *create* new content
(text, code, images) rather than just classifying or scoring existing input.
LLMs are one kind of generative AI.

**Simple analogy:**
The difference between a system that labels a photo "cat" (discriminative) and
one that draws a brand-new picture of a cat (generative).

**Why it matters in general:**
It's what makes automated patch-writing possible at all — the system isn't
picking from a fixed list of known fixes, it's producing new code text
tailored to the specific bug and file.

**How it is used in THIS project:**
The entire patch — the actual Python source code written back to
`checkout.py`, `cart.py`, etc. — is generated text, produced by
`call_llm()` and written by `guardrails.validate_and_write_patch()`.

**Example from THIS project:**
The corrected `calculate_average_item_price` function body is not copied from
anywhere in the codebase — it's generated fresh by the LLM in response to the
prompt.

**What I should say in a presentation:**
"This is a generative-AI application in the literal sense: the system's core
output is new code, not a classification or a score."

**Likely interviewer question:**
1. What's the difference between generative AI and a traditional rule-based
   bug fixer?
2. Could this hallucinate a fix that doesn't actually apply?

**Short answer:**
1. A rule-based fixer only handles patterns it was explicitly coded for;
   generative AI can propose a fix for a bug pattern it wasn't explicitly
   programmed to recognize.
2. Yes — that's exactly why guardrails (syntax/path validation) and the real
   pytest run exist as an independent check on the LLM's output.

---

### Concept: Prompt

**Simple definition:**
A prompt is the text input given to an LLM — instructions plus context —
that shapes what it generates.

**Simple analogy:**
A very detailed work order handed to a contractor: what the problem is, what
materials (code) they have to work with, and exactly what format to hand the
result back in.

**Why it matters in general:**
The quality and structure of the prompt directly determines whether the
model's output is usable, correctly scoped, and parseable by downstream code.

**How it is used in THIS project:**
`PATCH_PROMPT_TEMPLATE` and `build_prompt()` in `agent/planner_agent.py`
(lines 96-159) assemble the bug description, the retrieved symbol names, the
full contents of every relevant file, and (on a retry) the previous failure
output, into one prompt string.

**Example from THIS project:**
On a retry, `build_prompt`'s `failure_block` literally injects the previous
pytest failure text into the prompt, so the model sees concrete evidence of
what went wrong.

**What I should say in a presentation:**
"The prompt template is deliberately strict about output format — that's what
lets a regex reliably extract plan/file/code afterward, instead of hoping the
model's free-form answer happens to be parseable."

**Likely interviewer question:**
1. Why not just ask for a diff instead of the full file?
2. How do you keep the model from inventing files/functions that don't exist?

**Short answer:**
1. The prompt explicitly requires the full corrected file content — this
   simplifies writing the patch (no diff-application logic needed) at the
   cost of a larger prompt/response.
2. The prompt instructs "Do not invent functions, files, or behavior that
   isn't shown above" — but this is a prompt-level instruction, not a
   mechanically enforced guarantee (only path and syntax are mechanically
   checked).

---

### Concept: LLM API

**Simple definition:**
A network service (HTTP-based, wrapped in an SDK) that lets your code send a
prompt to a hosted LLM and get its generated text back, usually metered by
usage.

**Simple analogy:**
Calling a translation hotline: you send text in, a (very capable) service on
the other end sends transformed text back, and you're billed per call/word.

**Why it matters in general:**
It lets an application use a state-of-the-art model without hosting or
training one itself.

**How it is used in THIS project:**
`google-genai`'s `genai.Client(...).models.generate_content(...)` and
`groq.Groq(...).chat.completions.create(...)`, both called from
`call_llm()` in `agent/planner_agent.py`.

**Example from THIS project:**
`_get_gemini_client()` constructs the client once with an API key read from
the `GeminiAPI` environment variable and an explicit HTTP timeout.

**What I should say in a presentation:**
"I'm calling two different hosted LLM APIs through their official SDKs, not
running any model locally — that's a deliberate cost/complexity tradeoff."

**Likely interviewer question:**
1. What happens if the API key is missing?
2. Is this synchronous or streaming?

**Short answer:**
1. `_get_gemini_client()`/`_get_groq_client()` return `None` if the
   corresponding env var isn't set, so that provider is simply skipped in
   `call_llm()`; if both are unset, `call_llm` raises `RuntimeError("No LLM
   provider configured...")`.
2. Synchronous, single-shot — `generate_content()`/`chat.completions.create()`
   are called and awaited (blocking) for a full response; no streaming.

---

### Concept: Embeddings

**Simple definition:**
An embedding is a fixed-length list of numbers (a vector) that represents the
*meaning* of a piece of text, produced by a model trained so that texts with
similar meaning get numerically similar vectors.

**Simple analogy:**
Think of it as GPS coordinates for meaning — two ideas that are "close" in
meaning end up close together in this numeric space, the same way two
addresses close in meaning (both "coffee shops downtown") could be close on a
map.

**Why it matters in general:**
It lets a computer compare meaning mathematically (distance between vectors)
instead of only comparing exact text/keywords.

**How it is used in THIS project:**
`agent/retriever.py::get_embedder()` loads a `SentenceTransformer` model;
`index_repo()` calls `embedder.encode(documents)` to embed every code chunk,
and `retrieve_context()` calls `embedder.encode([bug_description])` to embed
the query the same way.

**Example from THIS project:**
The bug description *"...crashes with a ZeroDivisionError when the cart is
empty"* is embedded into a vector, even though the code for
`calculate_average_item_price` never contains the literal words
"ZeroDivisionError" or "crashes" — the vectors are still close because the
*meaning* overlaps (see Part 4 for depth).

**What I should say in a presentation:**
"Embeddings are what let the retrieval step match on meaning, not on
overlapping words."

**Likely interviewer question:**
1. What's the dimensionality of these embeddings?
2. Do code and English text get embedded the same way?

**Short answer:**
1. `all-MiniLM-L6-v2` produces 384-dimensional vectors — see Part 4.
2. Yes, identically — the same `SentenceTransformer.encode()` call and model
   is used for both code chunks and the natural-language bug description;
   there's no separate code-specific embedding model in this codebase.

---

### Concept: Vector

**Simple definition:**
In this context, a vector is just an ordered list of numbers (e.g. 384 of
them) — the mathematical form an embedding takes.

**Simple analogy:**
A list of ingredient-amount pairs, like a recipe reduced to pure numbers —
two recipes with similar numbers taste similar.

**Why it matters in general:**
Vectors are the data structure that makes "how similar are these two things"
a computable operation (distance/angle between vectors) rather than a vague
notion.

**How it is used in THIS project:**
`embedder.encode(...).tolist()` in `agent/retriever.py` produces Python lists
of floats that are stored in and queried against ChromaDB.

**Example from THIS project:**
`index_repo()` builds `embeddings = embedder.encode(documents).tolist()` — one
384-number list per code chunk.

**What I should say in a presentation:**
"Every chunk of code and every bug description ends up as one of these
numeric vectors — that's the common format that makes comparison possible."

**Likely interviewer question:**
1. What distance/similarity metric operates on these vectors?

**Short answer:**
1. **Not clearly established from the codebase** — ChromaDB's default
   distance metric is used (`collection.query(...)`), and the project code
   never explicitly configures a metric (e.g. cosine vs. L2). See Part 6.

---

### Concept: Semantic similarity

**Simple definition:**
A measure of how close two pieces of text are in *meaning*, as opposed to how
many exact words they share.

**Simple analogy:**
"My car won't start" and "the vehicle isn't turning on" are semantically
similar even though they share almost no words.

**Why it matters in general:**
It's what makes retrieval robust to the fact that a bug description and the
code that causes it almost never share vocabulary.

**How it is used in THIS project:**
`retrieve_context()`'s `collection.query()` call returns the chunks whose
embeddings are numerically closest to the bug description's embedding — this
*is* the semantic similarity search.

**Example from THIS project:**
`DEMO.md` calls this out explicitly: `calculate_average_item_price` ranks
first for a "ZeroDivisionError" bug description even though that phrase never
appears in the code.

**What I should say in a presentation:**
"Retrieval works on meaning, not keyword overlap — that's the whole point of
embedding both the code and the bug description into the same vector space."

**Likely interviewer question:**
1. How is this different from a `grep`/keyword search?

**Short answer:**
1. `grep` only matches literal substrings; this matches based on the model's
   learned notion of meaning, so paraphrases and error-implying descriptions
   still find the right code.

---

### Concept: Vector database

**Simple definition:**
A database purpose-built to store large numbers of vectors and answer
"which stored vectors are closest to this query vector" efficiently.

**Simple analogy:**
A librarian who doesn't file books alphabetically by title, but by *topic
closeness*, so "find me books about X" returns relevant books even if none of
their titles contain the word X.

**Why it matters in general:**
A plain SQL database has no efficient built-in way to answer "nearest
neighbor" queries over high-dimensional vectors at scale; vector databases
are built specifically for that.

**How it is used in THIS project:**
ChromaDB, via `chromadb.PersistentClient` in `agent/retriever.py`, is the
project's vector database — see Concept: ChromaDB and Part 6.

**Example from THIS project:**
`collection.query(query_embeddings=query_embedding, n_results=top_k)` in
`retrieve_context()` is the nearest-neighbor lookup.

**What I should say in a presentation:**
"ChromaDB is doing the actual nearest-neighbor search — I'm not writing that
algorithm myself."

**Likely interviewer question:**
1. Why ChromaDB over a plain SQL/NoSQL database?

**Short answer:**
1. A relational DB has no efficient native vector similarity search; ChromaDB
   is purpose-built for that and requires zero server setup (it's embedded/
   local via `PersistentClient`), matching this project's "100% local/free"
   goal.

---

### Concept: ChromaDB

**Simple definition:**
An open-source vector database that can run embedded in your own process
(no separate server) and persist its data to local disk files.

**Simple analogy:**
Like SQLite, but for vectors instead of rows/columns — a whole database
engine that lives inside your Python process and writes to a local folder.

**Why it matters in general:**
It removes the operational overhead (hosting, networking, auth) of a
production vector database while still providing real similarity search.

**How it is used in THIS project:**
`agent/retriever.py::get_client()` creates a
`chromadb.PersistentClient(path=CHROMA_PERSIST_DIR)` pointed at
`resume_version/chroma_store/`; `index_repo()` creates/repopulates a
collection named `"repo_chunks"`; `retrieve_context()` queries it.

**Example from THIS project:**
Every time `index_repo()` runs, it calls
`client.delete_collection(COLLECTION_NAME)` then
`client.create_collection(COLLECTION_NAME)` — a full rebuild, not an
incremental update (see Part 6).

**What I should say in a presentation:**
"ChromaDB runs embedded, in-process, persisting to a local folder — there's
no vector-database server to deploy or pay for."

**Likely interviewer question:**
1. Is this data shared across multiple repos/processes?
2. What happens on re-indexing?

**Short answer:**
1. All indexed repos share the same single collection (`"repo_chunks"`) in
   the same persistent store — indexing a second repo replaces the first
   repo's chunks (see Part 6/Part 16 for the implication).
2. The whole collection is dropped and rebuilt from scratch — see
   `index_repo()`, lines 86-90.

---

### Concept: RAG

**Simple definition:**
Retrieval-Augmented Generation: instead of asking an LLM to answer purely
from what it memorized during training, you first *retrieve* relevant,
up-to-date, specific information from your own data, and feed that into the
prompt so the LLM *generates* an answer grounded in it.

**Simple analogy:**
An open-book exam versus a closed-book exam — the LLM gets to "look up" the
actual current file before answering, instead of guessing from memory of
similar code it saw during training.

**Why it matters in general:**
An LLM has never seen your specific, private, possibly just-written
repository — RAG is how you give it that missing, current context at request
time without retraining it.

**How it is used in THIS project:**
The whole `agent/retriever.py` module plus the "read full files" step in
`run_react_loop` (agent/planner_agent.py lines 210-219) constitute the R
(retrieval); `call_llm()` is the G (generation). See Part 3 for the full
deep-dive.

**Example from THIS project:**
Without RAG, the LLM would have to guess at `checkout.py`'s contents from the
bug description alone; with RAG, it's handed the file's actual current
source.

**What I should say in a presentation:**
"RAG is what grounds the LLM's patch in this specific repo's actual code,
instead of it guessing plausible-looking code from training memory."

**Likely interviewer question:**
1. Why is RAG necessary here specifically?
2. What's retrieved vs. what's generated?

**Short answer:**
1. The LLM has never seen this exact repo/bug — RAG supplies the current,
   specific file contents it needs to write a correct patch (see Part 3 Q2).
2. Retrieved: the top-k relevant code chunks + the full files they live in.
   Generated: the plan, the target file choice, and the full corrected code.

---

### Concept: Retrieval

**Simple definition:**
The "R" in RAG — the act of searching a knowledge store (here, ChromaDB) for
the pieces of information most relevant to a query.

**Simple analogy:**
Searching a library's card catalog before writing a report, instead of
writing purely from memory.

**Why it matters in general:**
It narrows a potentially huge codebase down to the handful of pieces actually
relevant to the bug, which is both cheaper and more accurate than sending the
whole repo to the LLM.

**How it is used in THIS project:**
`agent/retriever.py::retrieve_context(bug_description, top_k=3)` — see lines
119-146.

**Example from THIS project:**
`run_react_loop`'s very first action: `TOOLS["retrieve_context"](bug_description, 3)`.

**What I should say in a presentation:**
"Retrieval is the step that keeps the LLM's context focused and small — top-3
chunks, not the whole repo."

**Likely interviewer question:**
1. What if retrieval picks the wrong code?

**Short answer:**
1. The LLM only gets to see (and therefore can only correctly patch) the
   files retrieval pointed at — if retrieval is wrong, the LLM is very likely
   to patch the wrong file; there's no fallback retrieval strategy in the
   code (see Part 16).

---

### Concept: Generation

**Simple definition:**
The "G" in RAG — the LLM producing new output text (here, a plan and a code
patch) conditioned on the retrieved context.

**Simple analogy:**
Writing the actual report, now that you've done the retrieval/research step.

**Why it matters in general:**
It's the step that turns "found the relevant information" into "produced a
usable answer/artifact."

**How it is used in THIS project:**
`call_llm(prompt)` in `agent/planner_agent.py` is the generation step; its
output is parsed by `parse_structured_response()`.

**Example from THIS project:**
The `CODE:` section of the LLM's response is the generated patch.

**What I should say in a presentation:**
"Generation only happens after retrieval has grounded the prompt in real,
current code."

**Likely interviewer question:**
1. Is generation deterministic?

**Short answer:**
1. **Not clearly established from the codebase** — the code doesn't set a
   `temperature` or any sampling parameter on either the Gemini or Groq call,
   so behavior follows each SDK's own default, which is not guaranteed to be
   deterministic; `DEMO.md` explicitly notes "LLM output isn't deterministic."

---

### Concept: Chunking

**Simple definition:**
Splitting a large document (here, a source file) into smaller pieces
("chunks") small enough to embed and retrieve individually.

**Simple analogy:**
Cutting a long book into chapters before indexing it, so a search can point
you to the relevant chapter instead of handing you the whole book.

**Why it matters in general:**
Embedding models and retrieval work best on focused, coherent pieces of text
— a whole file is too coarse (imprecise retrieval) and a single character is
too fine (meaningless).

**How it is used in THIS project:**
`agent/retriever.py::extract_chunks()` splits each `.py` file into one chunk
per top-level function/class using the AST (see Part 5 for why this beats
line-based splitting).

**Example from THIS project:**
`cart.py`'s `add_item` function becomes exactly one chunk; its `cart_total`
function becomes a separate chunk.

**What I should say in a presentation:**
"Chunking is what makes each retrieved unit a complete, self-contained piece
of code instead of an arbitrary slice."

**Likely interviewer question:**
1. What's the chunk granularity — file, function, or line?

**Short answer:**
1. Function/class level — one chunk per `ast.FunctionDef`, `ast.AsyncFunctionDef`,
   or `ast.ClassDef` node (see `extract_chunks`, lines 60-61).

---

### Concept: AST

**Simple definition:**
An Abstract Syntax Tree is a tree-shaped representation of source code's
actual grammatical structure (functions, classes, statements, expressions),
produced by *parsing* the code rather than just treating it as plain text.

**Simple analogy:**
The difference between reading a sentence as raw characters vs. as a
diagrammed sentence showing subject/verb/object — the AST is the "diagrammed"
version of code.

**Why it matters in general:**
It lets a program understand code *structurally* — where a function starts
and ends, what's nested inside what — instead of guessing from indentation or
blank lines.

**How it is used in THIS project:**
`extract_chunks()` calls Python's built-in `ast.parse(source)`, then
`ast.walk(tree)` to find every function/class node and use its `lineno`/
`end_lineno` to slice out its exact source text. `guardrails.py::validate_syntax()`
also uses `ast.parse()`, purely to check that LLM-generated code is
syntactically valid Python before it's written to disk.

**Example from THIS project:**
See Part 5 for a full worked example.

**What I should say in a presentation:**
"I use Python's own `ast` module twice: to chunk code along real function/
class boundaries for retrieval, and completely separately, as a guardrail —
to validate that LLM-generated code actually parses before it touches disk."

**Likely interviewer question:**
1. Why not use regex to find functions instead of `ast`?

**Short answer:**
1. Regex can't reliably handle all the ways Python code can be written
   (nested defs, decorators, multi-line signatures, strings that look like
   code); `ast.parse` uses Python's own real grammar, so it's exact.

---

### Concept: AI Agent

**Simple definition:**
A system built around an LLM that doesn't just answer once, but can take
actions (via tools), observe the results, and decide what to do next — often
in a loop — to accomplish a goal, rather than producing one static response.

**Simple analogy:**
The difference between asking a friend "what should I do about this leak?"
(one answer) versus having a plumber actually come, inspect, try a fix, check
if it worked, and try something else if it didn't.

**Why it matters in general:**
Many real tasks (like fixing a bug and confirming the fix works) can't be
solved with a single LLM response — they require actions and feedback.

**How it is used in THIS project:**
`agent/planner_agent.py::run_react_loop()` is the agent: it decides what tool
to call next, executes it via the `TOOLS` dict, and reacts to the result
(especially: retrying with real test failure output when a patch doesn't
work).

**Example from THIS project:**
The agent doesn't just generate a patch and stop — it runs `run_tests()`,
checks the result, and if it failed, loops back with that evidence.

**What I should say in a presentation:**
"This is agentic specifically because it acts (writes a patch, runs tests)
and reacts to the outcome, not because it just calls an LLM."

**Likely interviewer question:**
1. What makes this an "agent" rather than just a script that calls an LLM?
2. Does it use an agent framework like LangChain?

**Short answer:**
1. The presence of a tool-calling loop with observation-driven retries
   (see Concept: Agent vs normal LLM call) — not just one LLM call.
2. No — confirmed by `requirements.txt`/imports: it's a hand-written loop in
   `run_react_loop()`, no LangChain/LlamaIndex/agent-framework dependency
   anywhere in the codebase.

---

### Concept: Agent vs normal LLM call

**Simple definition:**
A normal LLM call is one request → one response, no follow-up action. An
agent wraps that call in a loop with tools, state, and a decision about
whether/how to continue.

**Simple analogy:**
Asking someone a single trivia question vs. giving them a task, letting them
try something, see if it worked, and try again if not.

**Why it matters in general:**
Single-shot LLM calls can't self-correct; agents can, at the cost of more
complexity, more calls (cost/latency), and needing explicit guardrails since
the system now *acts* on the world, not just talks.

**How it is used in THIS project:**
`call_llm()` (planner_agent.py, lines 63-93) is the "normal LLM call" — a
single request/response. `run_react_loop()` is what turns repeated calls to
it into an agent, by deciding to retry with new context when tests fail.

**Example from THIS project:**
A single `call_llm(prompt)` cannot know if its own patch worked; only the
surrounding loop — which calls `run_tests()` and inspects the boolean result —
can decide to retry.

**What I should say in a presentation:**
"`call_llm` alone is just a function call to an API. What makes the whole
thing an agent is `run_react_loop` wrapping it with tools, state, and
retry-on-failure logic."

**Likely interviewer question:**
1. Could you build this as just one big LLM call?

**Short answer:**
1. Not reliably — a single call has no way to verify its own patch actually
   fixes the bug (that requires literally running the test suite, which
   only the surrounding loop, not the LLM, can do), and no way to self-correct
   if it's wrong the first time.

---

### Concept: Tool

**Simple definition:**
A named, callable function that an agent's control loop can invoke to *do*
something (as opposed to *say* something) — read a file, run a test, write
data, search an index.

**Simple analogy:**
An assistant with a labeled toolbox (a search tool, a filing tool, a testing
tool) instead of only being able to talk.

**Why it matters in general:**
Tools are how an LLM-driven loop affects the real world (filesystem, test
runner, search index) in a controlled, inspectable way, instead of the LLM
somehow doing it "on its own."

**How it is used in THIS project:**
`agent/tools.py` defines exactly four tools —
`retrieve_context`, `read_file`, `write_patch`, `run_tests` — collected into
the `TOOLS` dict (lines 52-57), looked up by name inside `run_react_loop`.

**Example from THIS project:**
`TOOLS["run_tests"](repo_path)` in `run_react_loop` (line 273).

**What I should say in a presentation:**
"There are exactly four tools, each in `agent/tools.py`, and the loop calls
them by name through a dict — not by calling arbitrary functions the LLM
somehow names itself."

**Likely interviewer question:**
1. Does the LLM choose which tool to call?

**Short answer:**
1. No — the loop's Python control flow (`run_react_loop`) calls tools in a
   fixed sequence (`retrieve_context` → `read_file` → then, per attempt,
   `write_patch` → `run_tests`); the LLM only ever produces the `PLAN`/`FILE`/
   `CODE` content, it does not select which tool runs next. (Contrast with
   Concept: Tool orchestration below.)

---

### Concept: Tool orchestration

**Simple definition:**
The logic that decides, at each step, which tool to call, with what inputs,
and what to do with its output — the "control flow" layer above the tools
themselves.

**Simple analogy:**
The plumber's own judgment about which tool to pick up next, in what order,
based on what the last tool's result showed.

**Why it matters in general:**
Tools alone are just functions; orchestration is what turns them into a
coherent multi-step process aimed at a goal.

**How it is used in THIS project:**
`run_react_loop()` (agent/planner_agent.py, lines 191-299) is the
orchestrator: it always calls `retrieve_context` then `read_file` first, then
enters a `while budget.can_retry()` loop that calls `write_patch` then
`run_tests`, branching on outcome.

**Example from THIS project:**
If `write_patch` returns `write_ok = False` (a guardrail rejection), the loop
does **not** call `run_tests` at all that iteration — it records the failure
and retries the LLM call directly (line 266-270).

**What I should say in a presentation:**
"Orchestration here is deterministic Python control flow, not the LLM
freely deciding what to do next — that's a deliberate simplicity/safety
tradeoff for this project's scope."

**Likely interviewer question:**
1. Is the orchestration hardcoded or LLM-driven?

**Short answer:**
1. Hardcoded — the sequence of tool calls is fixed in `run_react_loop`'s
   Python code; the LLM only fills in the `PLAN`/`FILE`/`CODE` content within
   that fixed sequence.

---

### Concept: ReAct

**Simple definition:**
A pattern for LLM-driven loops where each cycle is explicitly:
**Thought** (reason about what to do next) → **Action** (call a tool) →
**Observation** (see the tool's result) — then repeat, using the observation
to inform the next thought.

**Simple analogy:**
A detective's method: think about what to check next, go check it, look at
what you found, then decide the next step based on that — instead of
guessing the whole solution up front.

**Why it matters in general:**
It gives an agent loop a structured way to use real-world feedback
(observations) to correct course, instead of committing to one plan blindly.

**How it is used in THIS project:**
`run_react_loop()` literally appends `{"step": "thought", ...}`,
`{"step": "action", ...}`, `{"step": "observation", ...}` dicts to a
`history` list at every stage (see lines 196-292) — the ReAct structure is
directly visible in the code and in every JSON report, not just described in
prose.

**Example from THIS project:**
See `reports/ed5b487d1cac.json` — its `history` array alternates exactly
thought/action/observation entries.

**What I should say in a presentation:**
"ReAct isn't just a buzzword here — every run's JSON report literally has
`step: thought / action / observation` entries you can point at."

**Likely interviewer question:**
1. What's the "Thought" step actually doing — is it an LLM call too?

**Short answer:**
1. No — the "thought" entries in this implementation are short, hardcoded
   narration strings appended by Python code (e.g. `"Retrieve relevant code
   context for the bug description."`), not a separate LLM reasoning call.
   The actual reasoning happens inside the LLM's `PLAN` output during the
   Action step. This is a simplified ReAct implementation, not the literal
   "ask the LLM what to think" version from the original ReAct paper.

---

### Concept: Thought / Action / Observation

**Simple definition:**
The three repeating parts of one ReAct cycle: Thought = what to do next and
why; Action = actually doing it (a tool call); Observation = the result of
that action, which becomes input to the next Thought.

**Simple analogy:**
"I should check the mailbox" (Thought) → walks to the mailbox (Action) →
"it's empty" (Observation) → informs the next Thought ("check again
tomorrow").

**Why it matters in general:**
Separating these three makes an agent's behavior auditable step-by-step,
instead of a monolithic black box.

**How it is used in THIS project:**
Every step of `run_react_loop` is tagged with one of these three `step`
values in the `history` list — see lines 196, 198, 201 for the first
Thought/Action/Observation triple.

**Example from THIS project:**
```
{"step": "thought", "detail": "Retrieve relevant code context for the bug description."}
{"step": "action", "tool": "retrieve_context", "input": {...}}
{"step": "observation", "detail": "Retrieved 3 chunk(s).", "chunks": [...]}
```

**What I should say in a presentation:**
"Each of these is a distinct, labeled entry in the run's history — you can
literally read a transcript of the agent's reasoning and actions after the
fact."

**Likely interviewer question:**
1. Is this history used for anything besides display?

**Short answer:**
1. No — **not clearly established that it's used for anything beyond being
   returned in the API response and persisted to the report JSON**; it is
   not fed back into future runs or used to train anything.

---

### Concept: Feedback loop

**Simple definition:**
A cycle where the output/result of a process is fed back in as input to
influence the next iteration of that same process.

**Simple analogy:**
A thermostat: it measures the room temperature (observation), and that
measurement feeds back into deciding whether to keep heating (next action).

**Why it matters in general:**
Without a feedback loop, retries are blind repeats; with one, each retry can
actually be an *informed correction*.

**How it is used in THIS project:**
`run_react_loop`'s `last_failure` variable: after a failed test run,
`last_failure = test_output` (line 292); on the next loop iteration,
`build_prompt(..., last_failure)` injects that real pytest output into the
next prompt via `failure_block` (planner_agent.py lines 147-152).

**Example from THIS project:**
ARCHITECTURE.md §4's worked example: attempt 1's actual `AssertionError`
text becomes part of attempt 2's prompt, which is what lets the LLM
diagnose the real off-by-one instead of guessing again blindly.

**What I should say in a presentation:**
"The retry isn't 'ask again' — it's 'ask again, and here's exactly what went
wrong last time, verbatim from pytest.'"

**Likely interviewer question:**
1. Is the *entire* test output fed back, or a summary?

**Short answer:**
1. The raw test output, truncated to its last 2000 characters
   (`test_output[-2000:]`, planner_agent.py lines 278/283) — not summarized
   or LLM-processed first.

---

### Concept: Guardrails

**Simple definition:**
Mechanically enforced checks and limits placed around an AI system's actions
to prevent unsafe, invalid, or unbounded behavior — independent of whether
the AI "chooses" to behave well.

**Simple analogy:**
A tool with a safety guard that physically can't let the blade touch your
hand, regardless of how careful or careless you are — not a warning label
you're trusting people to read.

**Why it matters in general:**
LLM output can't be fully trusted (bad paths, invalid syntax, infinite
retries) — guardrails are code-level checks that don't rely on the model
behaving correctly.

**How it is used in THIS project:**
The entire `agent/guardrails.py` module — see Part 9 for the full
breakdown of every specific guardrail.

**Example from THIS project:**
`validate_and_write_patch()` refuses to write a patch whose target path
resolves outside `repo_root`, or whose code fails `ast.parse()` — regardless
of what the LLM said.

**What I should say in a presentation:**
"Guardrails here are enforced in code that the LLM's output has to pass
through — not a prompt instruction I'm hoping the model follows."

**Likely interviewer question:**
1. What's the difference between a guardrail and just a good prompt?

**Short answer:**
1. A prompt instruction ("don't write outside the repo") can be ignored or
   misunderstood by the model; a guardrail is a check in Python code that
   runs regardless of what the model actually output, and can mechanically
   refuse the write.

---

### Concept: API

**Simple definition:**
Application Programming Interface — a defined way for one piece of software
to call into another (a function signature, an HTTP endpoint, an SDK method)
without needing to know its internals.

**Simple analogy:**
A restaurant menu: you don't need to know how the kitchen works, you just
need to know what you can order (the interface) and what you'll get back.

**Why it matters in general:**
APIs let independently built systems (this project's backend, an HTTP client,
Gemini's servers) interoperate through a defined contract.

**How it is used in THIS project:**
Two senses: (1) this project *exposes* an API via FastAPI (`main.py`); (2) it
*consumes* two external LLM APIs (Gemini, Groq) via their SDKs.

**Example from THIS project:**
`POST /resolve-issue` is this project's own exposed API endpoint.

**What I should say in a presentation:**
"This project is both an API consumer, of Gemini and Groq, and an API
provider, via its own FastAPI routes."

**Likely interviewer question:**
1. Is this a public API?

**Short answer:**
1. No — it runs locally (`uvicorn main:app --reload`), bound to
   `127.0.0.1` by default; nothing in the code deploys it publicly.

---

### Concept: REST API

**Simple definition:**
An API style built around HTTP methods (GET, POST, etc.) and resource-shaped
URLs, typically exchanging JSON, where each request is self-contained
(stateless).

**Simple analogy:**
A structured order form with fixed fields (method + URL + JSON body) instead
of a free-form conversation.

**Why it matters in general:**
It's the dominant, well-understood way to expose backend functionality to any
HTTP-capable client (browser, curl, another service).

**How it is used in THIS project:**
`main.py` defines three functional routes: `POST /index-repo`,
`POST /resolve-issue`, `GET /report/{run_id}` (plus `GET /` for a message).

**Example from THIS project:**
`POST /resolve-issue` with a JSON body `{"repo_path": ..., "bug_description":
..., "max_retries": ...}` returns the full report as JSON.

**What I should say in a presentation:**
"It's a small, clean REST surface — index a repo, resolve an issue, fetch a
past report — with FastAPI generating the docs automatically."

**Likely interviewer question:**
1. Is `/resolve-issue` synchronous — does the HTTP request block until the
   whole agent run finishes?

**Short answer:**
1. Yes — `resolve_issue_endpoint()` calls `resolve_issue()` directly and
   returns its result; there's no background job/polling pattern in the
   code, so the HTTP client waits for the entire ReAct loop (possibly
   dozens of seconds to a few minutes) to finish.

---

### Concept: HTTP

**Simple definition:**
HyperText Transfer Protocol — the request/response protocol the web (and
REST APIs) run over: a client sends a request (method, URL, headers, maybe a
body), a server sends back a response (status code, headers, body).

**Simple analogy:**
The postal system's standardized envelope format — as long as both sides
follow the same envelope conventions, any sender/receiver pair can
communicate.

**Why it matters in general:**
It's the common transport every REST API, browser, and most LLM SDKs run
over.

**How it is used in THIS project:**
Uvicorn (the ASGI server) speaks HTTP to serve `main.py`'s FastAPI routes;
`google-genai`/`groq` SDKs speak HTTP under the hood to reach their APIs.

**Example from THIS project:**
`POST /resolve-issue` is one HTTP request/response cycle from the Swagger UI
or any HTTP client.

**What I should say in a presentation:**
"HTTP is the transport layer underneath both halves of this project — serving
my own API, and calling out to the LLM providers' APIs."

**Likely interviewer question:**
1. What HTTP status codes does the API use?

**Short answer:**
1. `HTTPException(status_code=400, ...)` for a missing `repo_path`
   directory, `404` for an unknown `run_id` in `GET /report/{run_id}` — see
   `main.py` lines 42-43, 50-51, 58-59; otherwise FastAPI's default `200`.

---

### Concept: FastAPI

**Simple definition:**
A Python web framework for building APIs that uses type-annotated function
signatures and Pydantic models to auto-generate request validation and
interactive documentation (Swagger UI).

**Simple analogy:**
A form-builder that, once you describe the fields you want, automatically
validates submissions and generates a fillable web form for testing it — you
just write what the data should look like.

**Why it matters in general:**
It removes a lot of manual boilerplate (parsing JSON, validating types,
writing API docs) compared to lower-level frameworks.

**How it is used in THIS project:**
`main.py`'s `app = FastAPI(...)` plus `@app.get`/`@app.post` decorators
define every route; `IndexRepoRequest`/`ResolveIssueRequest` Pydantic models
define and validate request bodies.

**Example from THIS project:**
`http://127.0.0.1:8000/docs` — the interactive Swagger UI FastAPI generates
automatically from these route/model definitions, used throughout `DEMO.md`.

**What I should say in a presentation:**
"FastAPI is doing request parsing, validation, and interactive docs for free
— `main.py` itself is almost pure delegation to `agent.retriever`/
`agent.loop`."

**Likely interviewer question:**
1. Does `main.py` contain any business logic?

**Short answer:**
1. No — each route is a thin delegation to an already independently-runnable
   function (`retriever.index_repo`, `loop.resolve_issue`), plus a directory-
   existence check via `os.path.isdir`.

---

### Concept: Uvicorn

**Simple definition:**
An ASGI (Asynchronous Server Gateway Interface) server — the actual program
that listens on a network socket, accepts HTTP connections, and hands them to
your FastAPI application to handle.

**Simple analogy:**
FastAPI writes the restaurant's menu and kitchen procedures; Uvicorn is the
front door and host stand that actually lets customers in and seats them.

**Why it matters in general:**
A web framework defines *how* to handle a request; it still needs a server
process to actually accept network connections — that's Uvicorn's job here.

**How it is used in THIS project:**
Run via `uvicorn main:app --reload` (README/DEMO.md) — `main:app` tells
Uvicorn to serve the `app` object defined in `main.py`.

**Example from THIS project:**
Without Uvicorn, `main.py`'s `app = FastAPI(...)` is just an importable
Python object with no way to actually receive HTTP traffic.

**What I should say in a presentation:**
"FastAPI defines the app; Uvicorn is what actually serves it over the
network."

**Likely interviewer question:**
1. What does `--reload` do?

**Short answer:**
1. Auto-restarts the server process when source files change — a dev
   convenience, not something you'd use in production.

---

### Concept: Pydantic

**Simple definition:**
A Python library for defining data models with type annotations that
automatically validates and parses input data against those types, raising
clear errors on mismatch.

**Simple analogy:**
A strict intake form that automatically rejects submissions with the wrong
field types (e.g. text where a number was required) before they ever reach
your actual processing logic.

**Why it matters in general:**
It moves input validation out of hand-written `if`-checks into declarative
model definitions, and FastAPI uses it to auto-generate both validation and
API docs.

**How it is used in THIS project:**
`main.py`'s `IndexRepoRequest(BaseModel)` and `ResolveIssueRequest(BaseModel)`
(lines 25-32) declare the exact shape of each POST body, including a default
(`max_retries: int = 2`).

**Example from THIS project:**
POSTing `{"repo_path": "sample_repo", "bug_description": "...", "max_retries": 2}`
to `/resolve-issue` is validated against `ResolveIssueRequest` automatically
by FastAPI before `resolve_issue_endpoint()`'s body ever runs.

**What I should say in a presentation:**
"Pydantic models are what let FastAPI reject a malformed request body before
any of my own code runs."

**Likely interviewer question:**
1. What happens if `bug_description` is missing from the request?

**Short answer:**
1. FastAPI/Pydantic reject the request automatically with a `422
   Unprocessable Entity` validation error, before `resolve_issue_endpoint`'s
   body executes.

---

### Concept: pytest

**Simple definition:**
A Python testing framework that discovers and runs test functions
(conventionally named `test_*`) and reports pass/fail results.

**Simple analogy:**
A checklist inspector: it runs every named check in a file and tells you
exactly which ones passed and which failed, with the specific assertion that
broke.

**Why it matters in general:**
It's the standard way Python projects verify correctness automatically,
instead of manually re-checking behavior by hand.

**How it is used in THIS project:**
Two distinct roles: (1) `agent/tools.py::run_tests()` shells out to `pytest`
against the *target* repo (`sample_repo`/`library_repo`) as the agent's
correctness check; (2) `tests/test_agent.py` is this project's *own* test
suite, verifying the agent's own code (guardrails, retriever).

**Example from THIS project:**
`sys.executable -m pytest <repo_path> -v` (tools.py line 40) is the exact
command run as a subprocess.

**What I should say in a presentation:**
"pytest plays two roles here — it's both how I test my own agent code, and
literally the mechanism the agent uses to check whether its own patch
worked."

**Likely interviewer question:**
1. Does the agent only run the specific test for the bug it's fixing?

**Short answer:**
1. No — it runs the *entire* test suite under `repo_path` (`pytest
   <repo_path> -v`, no test-selection filter), which is the structurally
   correct regression check, but means unrelated pre-existing failures in the
   same repo also count against the run's overall pass/fail status (see
   README's "Note on running this against the whole repo" and Part 24).

---

### Concept: subprocess

**Simple definition:**
Running a separate operating-system process from within your program (as
opposed to calling a function in-process), and optionally capturing its
output, exit code, or enforcing a timeout on it.

**Simple analogy:**
Delegating a task to a separate contractor who works independently, and you
wait for them to report back (or you give up on them if they take too long).

**Why it matters in general:**
It's necessary to run `pytest` as its own isolated process (with its own
Python import state) rather than trying to import and run tests inside the
agent's own process, and it lets you enforce timeouts and avoid shell
injection risk.

**How it is used in THIS project:**
`agent/tools.py::run_tests()` uses `subprocess.run([sys.executable, "-m",
"pytest", str(repo_path), "-v"], capture_output=True, text=True,
timeout=timeout, shell=False)`.

**Example from THIS project:**
`subprocess.TimeoutExpired` is explicitly caught (lines 48-49) and converted
into a clean `(False, "Test run timed out...")` result instead of an
unhandled exception.

**What I should say in a presentation:**
"Running pytest as a real subprocess, with an argument list (not a shell
string) and an explicit timeout, is what makes it both safe from shell
injection and safe from hanging forever."

**Likely interviewer question:**
1. Why not just call pytest's Python API directly (`pytest.main(...)`)
   in-process?

**Short answer:**
1. **Not explicitly stated in the code/docs as the reason**, but a reasonable
   inference: an in-process call would share the agent's own Python
   environment/import cache with the target repo's code and tests, risking
   import collisions and making a timeout/crash in the target's tests able to
   affect the agent process itself; a subprocess isolates that risk (see
   Part 9's timeout/shell=False guardrail).

---

### Concept: environment variables

**Simple definition:**
Key-value strings set in the operating system/process environment that a
program can read at runtime — a common way to configure secrets (like API
keys) without hardcoding them in source code.

**Simple analogy:**
Sticky notes left on your desk before you start work, rather than writing
instructions permanently inside the document itself — easy to change per
machine/person without editing the document.

**Why it matters in general:**
It keeps secrets (API keys) out of source control and lets the same code run
with different configuration in different environments.

**How it is used in THIS project:**
`agent/planner_agent.py` reads `GEMINI_API_KEY = os.getenv("GeminiAPI")` and
`GROQ_API_KEY = os.getenv("GroqAPI")` (lines 26-27), populated from a `.env`
file via `python-dotenv`'s `load_dotenv()` (line 24).

**Example from THIS project:**
`.env.example` shows the expected format:
```
GeminiAPI=your_gemini_api_key_here
GroqAPI=your_groq_api_key_here
```

**What I should say in a presentation:**
"API keys live in a `.env` file, loaded via `python-dotenv`, never hardcoded
or committed."

**Likely interviewer question:**
1. What are the exact environment variable names?

**Short answer:**
1. `GeminiAPI` and `GroqAPI` — note these are **not** the more conventional
   `GEMINI_API_KEY`/`GROQ_API_KEY` naming; this is a specific, deliberate
   detail of this codebase's own `.env` contract (confirmed identically in
   `.env.example` and `agent/planner_agent.py`).

---

### Concept: model fallback

**Simple definition:**
Automatically trying an alternative model/provider if the primary one fails
or is unavailable, so a single provider's outage or quota limit doesn't stop
the whole system.

**Simple analogy:**
Calling your first-choice plumber; if they don't pick up, automatically
trying a second plumber, without you having to notice and redial yourself.

**Why it matters in general:**
Free-tier LLM APIs have daily quotas; a single-provider design would simply
stop working once that quota is hit.

**How it is used in THIS project:**
`call_llm()` (agent/planner_agent.py, lines 63-93) implements **two layers**
of fallback: (1) within Gemini, tries `GEMINI_MODELS = ["gemini-3-flash-preview",
"gemini-3.1-flash-lite"]` in order; (2) across providers, falls back to Groq's
`llama-3.3-70b-versatile` if every Gemini model attempt raised an exception.
It only raises `RuntimeError` if *every* attempt across both providers fails.

**Example from THIS project:**
If `gemini-3-flash-preview` raises (e.g. quota exhausted), the same
`call_llm` call transparently tries `gemini-3.1-flash-lite` next, then Groq,
all within one `call_llm(prompt)` invocation from `run_react_loop`.

**What I should say in a presentation:**
"There are two fallback layers in a single function: model-level within
Gemini, then provider-level from Gemini to Groq — the caller (`run_react_loop`)
never has to know or care which one actually answered."

**Likely interviewer question:**
1. How does the caller know which provider/model actually responded?
2. What if neither provider is configured?

**Short answer:**
1. `call_llm` returns `{"text", "provider", "model"}` — `run_react_loop`
   records `attempt_record["provider"]`/`["model"]` from this into the
   history/report (lines 246-247).
2. `call_llm` raises `RuntimeError("No LLM provider configured: set
   GeminiAPI and/or GroqAPI in .env")` (line 92) if neither client could be
   constructed — the loop catches this and ends the run with
   `status: "llm_error"` for that attempt, then stops the whole loop (`break`,
   line 244) rather than retrying.

---

# PART 3 — RAG DEEP DIVE

**1. What problem RAG solves**: an LLM's knowledge is frozen at training time
and it has never seen your specific, private, possibly-just-edited
repository. RAG supplies the missing, current, specific information (the
actual file contents) at request time, in the prompt itself.

**2. Why an LLM alone is insufficient for this project**: to fix
`calculate_average_item_price`'s ZeroDivisionError, the model must know that
function's *exact current* source — its real variable names, its real
surrounding code, its real imports. It cannot have memorized this specific
file (it's a small fixture repo authored for this project); without RAG the
model would have to hallucinate plausible-looking code, which would almost
certainly not match the real file and would very likely fail
`guardrails.validate_syntax` or simply not compile against the rest of the
repo, and even if it happened to parse, `run_tests()` would very likely still
fail because the LLM's guessed code wouldn't actually match the surrounding
code's real interfaces (import names, function signatures, other functions
it calls).

**3. Retrieval vs generation**: retrieval finds *existing* information
(top-k code chunks from ChromaDB); generation *creates new* content (the
LLM's patch). This project does retrieval in `agent/retriever.py`, and
generation in `agent/planner_agent.py::call_llm()`.

**4. What is a chunk?**: one retrievable, embeddable unit of text — in this
project, one complete Python function or class body (see `extract_chunks()`,
retriever.py lines 43-75).

**5. Why code needs special chunking**: prose can often be split by
paragraph or sentence with little harm; code has hard structural boundaries
(a function isn't "finished" until its closing line) — splitting mid-function
would hand the LLM half a function, useless for understanding or editing it.
See Part 5 for the full AST rationale.

**6. What is an embedding?**: see Part 2/Part 4 — a numeric vector
representing meaning, produced by `sentence-transformers`.

**7. How text/code becomes an embedding**: `embedder.encode(documents)` in
`index_repo()` (retriever.py line 102) — the `SentenceTransformer` model
(`all-MiniLM-L6-v2`) processes each chunk's source text and outputs a
384-number vector per chunk.

**8. What semantic similarity means**: how close two embeddings are in
vector space, used as a proxy for how close their *meanings* are — see Part
2's Concept: Semantic similarity.

**9. What a vector database does**: stores vectors + their associated
metadata/original content, and answers "which stored vectors are nearest to
this query vector" efficiently — ChromaDB, here.

**10. What ChromaDB does specifically**: persists the `"repo_chunks"`
collection to local disk (`chroma_store/`), and implements
`collection.add(...)` (index-time) and `collection.query(...)`
(retrieval-time) — see Part 6.

**11. How indexing works**: `index_repo(repo_path)` — walk every `.py` file
under `repo_path` (`Path(repo_path).rglob("*.py")`), extract chunks from each
via `extract_chunks()`, embed *all* chunks in a single batched
`embedder.encode(documents)` call, then `collection.add(documents=...,
embeddings=..., ids=..., metadatas=...)` in one call. The collection is
dropped and rebuilt from scratch every time (`delete_collection` then
`create_collection`, lines 86-90) — there is no incremental/partial update.

**12. How querying works**: `retrieve_context(bug_description, top_k)` embeds
the single query string (`embedder.encode([bug_description])`), then calls
`collection.query(query_embeddings=query_embedding, n_results=top_k)`, which
returns the `top_k` nearest chunks by whatever distance ChromaDB's default
metric computes, along with their stored metadata and distance values.

**13. What top-k means**: return only the `k` closest/most relevant results
instead of every match — here `top_k` defaults to `3` (both in
`retrieve_context`'s default argument and in `run_react_loop`'s call,
`TOOLS["retrieve_context"](bug_description, 3)`, line 197).

**14. What happens when the bug description is embedded**: it's passed as a
single-element list to `embedder.encode([bug_description])`
(retriever.py line 128) — same model, same embedding space as the code
chunks, which is *why* comparing them is meaningful at all (see Part 4).

**15. How relevant code is retrieved**: the resulting query embedding is
compared against every stored chunk embedding by ChromaDB's ANN (approximate
nearest neighbor) index; the 3 closest chunks (by distance) are returned with
their `file_path`, `symbol_name`, `symbol_type`, and `distance`
(retrieve_context, lines 135-146).

**16. Why the project uses AST-based chunks**: guarantees every retrieved
result is a syntactically complete function or class — never a truncated
mid-function fragment — so the LLM (and a human reading the report) sees
coherent code. See Part 5.

**17. Why the system subsequently reads the full files**: a retrieved chunk
is only one function/class in isolation — it may call other functions in the
same file, use module-level constants (e.g. `DISCOUNT_TIERS` in
`discounts.py`), or need imports the LLM must preserve. `run_react_loop`
explicitly reads the *entire current file* for every unique retrieved
`file_path` (lines 207-219) before ever calling the LLM, specifically so the
LLM edits real, complete, current content — not a reconstruction from
memory of one isolated fragment (this reasoning is stated directly in the
code's own comment at lines 207-209).

**18. Limitations of this RAG implementation** (see also Part 16):
- Retrieval is over a fixed `top_k=3` — if the truly relevant code isn't in
  the top 3 nearest chunks, it's never seen by the LLM at all.
- Only `.py` files are indexed (`rglob("*.py")`) — non-Python source,
  config, or documentation is invisible to retrieval.
- Only top-level `FunctionDef`/`AsyncFunctionDef`/`ClassDef` nodes are
  chunked (see Part 5) — module-level code outside any function/class (e.g.
  bare module-level statements) is not captured as its own chunk.
- The whole collection is rebuilt on every `index_repo()` call — no
  incremental indexing, so large repos re-embed everything every run.
- A single shared ChromaDB collection name (`"repo_chunks"`) is used
  regardless of which repo was indexed — indexing a second repo replaces the
  first's chunks entirely (see Part 6, Part 16).

**19. What could go wrong in retrieval**:
- Wrong top-k results if the bug description is vague or uses vocabulary
  very different from the code and its docstrings/comments.
- A relevant chunk ranks 4th or lower and is silently never retrieved.
- Retrieval picks a chunk from the *wrong* file if two files have similarly
  worded code (e.g. two `get_x` functions).
- If `index_repo` was never run for this repo (or a *different* repo was
  indexed most recently), `retrieve_context` either returns irrelevant chunks
  from the wrong repo or an empty list.

**20. How RAG differs from fine-tuning**: fine-tuning permanently updates a
model's weights on new/specific data (expensive, slow, and the model's
knowledge is baked in and can go stale as code changes); RAG leaves the model
completely unchanged and instead retrieves fresh, current information at
request time, so it always reflects the *current* state of the target repo
(e.g. the very last edit before this run) — a fine-tuned model could never
stay this current without being retrained after every code change. This
project uses RAG for exactly that reason (see Part 21's "Why not fine-tuning?").

## The exact RAG flow in this project, traced with a real example

**Bug** (this is one of the five real seeded bugs in `sample_repo/BUGS.md`,
Bug 1):
> "Checking out with an empty cart crashes with a ZeroDivisionError instead
> of returning a zero total."

Trace, using the actual functions/files involved:

1. **`repo_path`** = `sample_repo/`. `agent/loop.py::resolve_issue()` first
   calls `retriever.index_repo("sample_repo")`.
2. **Chunking**: `index_repo` walks `sample_repo/*.py` — `cart.py`,
   `checkout.py`, `discounts.py`, `inventory.py`, and the four `test_*.py`
   files. `extract_chunks("sample_repo/checkout.py")` parses it with
   `ast.parse`, walks the tree, and yields two chunks: `calculate_average_item_price`
   (a `FunctionDef`) and `checkout` (a `FunctionDef`).
3. **Embedding**: all chunks across all files (both real functions and test
   functions — `test_*.py` files are `.py` files too, so their `test_`
   functions are chunked and embedded exactly the same way) are embedded in
   one batch via `embedder.encode(documents)`.
4. **Storage**: `collection.add(...)` stores each chunk's embedding plus
   metadata (`file_path`, `symbol_name`, `symbol_type`, `start_line`,
   `end_line`) in ChromaDB's `"repo_chunks"` collection under
   `chroma_store/`.
5. **Query embedding**: `run_react_loop` calls
   `TOOLS["retrieve_context"](bug_description, 3)` →
   `retriever.retrieve_context(...)` → `embedder.encode([bug_description])`
   turns the sentence above into one 384-dim vector.
6. **Vector search**: `collection.query(query_embeddings=..., n_results=3)`
   returns the 3 nearest chunk embeddings. Confirmed by a real saved report
   (`reports/ed5b487d1cac.json`), the actual top-3 hits for this exact bug
   description were: `test_checkout_empty_cart_does_not_crash`,
   `calculate_average_item_price`, `checkout` — i.e. it found both the
   *test* for this bug and the *buggy function itself* among the top 3,
   purely from semantic similarity (no literal word overlap with
   "ZeroDivisionError" in the source).
7. **Unique files**: `run_react_loop` dedupes the `file_path`s from those 3
   chunks: `test_checkout.py` and `checkout.py`.
8. **Full file read**: `TOOLS["read_file"](path)` reads the *entire, current*
   contents of both files (not just the two isolated chunks).
9. **Prompt construction**: `build_prompt(bug_description, context,
   file_contents, last_failure=None)` assembles: the bug description, a
   bullet list of the 3 retrieved symbol names/types/files, the full contents
   of `test_checkout.py` and `checkout.py`, and (on attempt 1) no failure
   block yet.
10. **LLM call**: `call_llm(prompt)` sends this to Gemini
    (`gemini-3-flash-preview`), which — per the same real report — returned a
    plan: *"Modify calculate_average_item_price to return 0.0 when the cart
    is empty to avoid a ZeroDivisionError."*, targeting `checkout.py`.

This is real, logged output from this codebase, not a hypothetical — see
`reports/ed5b487d1cac.json` for the full JSON.

---

# PART 4 — EMBEDDINGS DEEP DIVE

**What an embedding is**: a fixed-length array of floating-point numbers
that a trained neural network (here, a sentence-transformer) outputs for a
given input text, positioned so that inputs with similar *meaning* produce
numerically nearby vectors.

**Why numbers are used**: computers can't directly compare "meaning" —
turning meaning into numbers is what makes similarity a computable operation
(distance/angle between two lists of numbers) instead of a vague, unmeasurable
notion.

**Dimensions**: `all-MiniLM-L6-v2` (the model this project loads) produces
**384-dimensional** vectors — i.e. 384 numbers per chunk/query. (This is a
well-documented property of that specific published model; the project's own
code does not print or assert this dimensionality anywhere, but it is not in
question — it's a fixed property of the model architecture the code loads by
name.)

**Semantic meaning**: the position of a text's vector in this 384-dimensional
space is meant to encode what the text is *about* / *means*, learned during
the model's training on large amounts of paired/similar text.

**Similarity**: computed as a distance (or related metric) between two
vectors — smaller distance implies more similar meaning. ChromaDB computes
this for you inside `collection.query()`.

**Why similar meanings produce nearby vectors**: this is a property the
embedding model was specifically *trained* to have (sentence-transformer
models are trained so that sentences with similar meaning end up close in
their output vector space) — it is not something this project's own code
implements; this project only *uses* a pretrained model that already has
this property.

**Why keyword search is different**: keyword/text search (e.g. `grep`, SQL
`LIKE`) matches on literal substring/token overlap; it would completely miss
`calculate_average_item_price` for a query containing "ZeroDivisionError"
since that string never appears in the function. Embedding-based search
instead compares *meaning*, so it succeeds exactly where keyword search would
fail (this contrast is stated explicitly in `DEMO.md`'s Step B script).

**What sentence-transformers does**: it's the Python library
(`sentence-transformers` package) that wraps a transformer model and exposes
a simple `.encode(list_of_strings) -> array_of_vectors` interface, hiding the
tokenization/model-forward-pass details.

**What `all-MiniLM-L6-v2` does**: it is the specific pretrained model this
project loads by name (`SentenceTransformer("all-MiniLM-L6-v2")`,
retriever.py line 26) — a small (6-layer, "Mini") transformer distilled for
fast, good-quality general-purpose sentence embeddings; chosen (by
inference — see Part 14) for being small/fast enough to run locally on CPU
with no GPU requirement, rather than a larger, slower, more accurate model.

**Where the model is loaded**: `agent/retriever.py::get_embedder()`
(lines 23-27).

**When it is loaded**: lazily, on first use — `get_embedder()` checks a
module-level `_embedder` global and only constructs
`SentenceTransformer("all-MiniLM-L6-v2")` the first time it's called in a
process; subsequent calls reuse the same in-memory instance (a singleton
pattern, avoiding the cost of reloading the model on every embed call).

**Whether embeddings require an API**: no network API call — the model runs
locally once loaded.

**Whether they run locally**: yes — CPU (or GPU if available) inference,
entirely within the same Python process; no external service is called for
embedding.

**What happens on first run**: `sentence-transformers` downloads the
`all-MiniLM-L6-v2` model weights (~90 MB per README/DEMO.md) from the
internet the first time it's used, and caches them locally (in the
library's own cache directory) — every subsequent run reuses the cached
copy and needs no internet for embeddings.

**How the resulting embeddings reach ChromaDB**: `index_repo()` calls
`embeddings = embedder.encode(documents).tolist()` (converting the model's
native NumPy array output into plain Python lists), then passes that list
directly into `collection.add(documents=documents, embeddings=embeddings,
ids=ids, metadatas=metadatas)` — the embeddings are computed by this
project's own code and handed to ChromaDB pre-computed; ChromaDB does not
compute them itself here. The same pattern applies at query time:
`retrieve_context()` computes `query_embedding =
embedder.encode([bug_description]).tolist()` and passes it into
`collection.query(query_embeddings=query_embedding, ...)`.

**Distance/similarity calculation specifics**: the actual similarity
computation happens *inside* ChromaDB's `collection.query()` call — this
project's own code never computes a distance itself. `results.get("distances", ...)`
(retriever.py line 133) simply reads back whatever ChromaDB computed and
exposes it in each result dict's `"distance"` field. **The exact metric
(cosine vs. L2/Euclidean vs. inner product) is not configured anywhere in
this project's code** (no `metadata={"hnsw:space": ...}` or similar is passed
to `create_collection`), so it is **not clearly established from the
codebase** which specific metric is in effect — it follows whatever
ChromaDB's own default is for a collection created without an explicit
space configuration. What *is* directly verified from the code and from
`tests/test_agent.py::test_retriever_ranks_by_relevance` is that **lower
distance = more relevant**, and results are returned already sorted so the
closest match is first (`assert distances == sorted(distances)`).

---

# PART 5 — AST DEEP DIVE

**What source code normally looks like**: to a text editor (or to Python
before parsing), source code is just a sequence of characters/lines — no
inherent structure the computer understands until something parses it.

**What parsing means**: analyzing that character sequence according to a
language's grammar and producing a structured representation of it — in
Python's case, an AST.

**What an AST is**: an Abstract Syntax Tree — a tree of node objects, each
representing one syntactic construct (a function definition, an `if`
statement, a binary operation, a constant), with child nodes representing
the constructs nested inside it.

**Why AST is a tree**: because code itself is nested — a function contains
statements, an `if` contains a body, a body contains expressions — a tree is
the natural shape for "things containing other things."

**Example Python code**:
```python
def add_item(cart, product_id, quantity=1, seen=[]):
    if product_id not in seen:
        seen.append(product_id)
    cart.append({"product_id": product_id, "quantity": quantity})
    return seen
```
(this is the real, currently-buggy `cart.py::add_item` in `sample_repo/`)

**Corresponding conceptual AST** (simplified):
```
Module
 └── FunctionDef (name="add_item", lineno=4, end_lineno=8)
      ├── args: cart, product_id, quantity=1, seen=[]
      └── body:
           ├── If
           │    ├── test: Compare(product_id not in seen)
           │    └── body: Expr(Call(seen.append, [product_id]))
           ├── Expr(Call(cart.append, [Dict{...}]))
           └── Return(seen)
```

**`FunctionDef`**: the AST node type for a regular `def name(...): ...`
function definition. This project checks for it directly:
`isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))`
(retriever.py line 61).

**`AsyncFunctionDef`**: the AST node type for `async def name(...): ...`.
This project explicitly includes it in the same `isinstance` check — so
`async def` functions are chunked exactly like regular functions, even
though none of the actual fixture repos (`sample_repo/`, `library_repo/`)
happen to contain any `async def` functions (checked: none of the source
files read for this document use `async`).

**`ClassDef`**: the AST node type for `class Name: ...`. Also included in
the same check — meaning a whole class (including all of its methods) is
captured as **one single chunk**, not one chunk per method — see
Limitations below.

**`lineno`**: the 1-indexed source line number where a node *starts*. Used
in `extract_chunks()` as `start = node.lineno - 1` (converting to a
0-indexed offset into the `lines` list).

**`end_lineno`**: the 1-indexed line number where a node *ends*. Used as
`end = getattr(node, "end_lineno", node.lineno)` — the `getattr` fallback to
`node.lineno` guards against older Python versions/node types where
`end_lineno` might be absent, though on the Python versions this project
targets (3.10+), function/class nodes reliably have it.

**`ast.walk()`**: a stdlib function that yields *every* node in a tree,
recursively, in no guaranteed particular traversal order (it's a
breadth-first-ish generator over `ast.iter_child_nodes`). `extract_chunks()`
uses `for node in ast.walk(tree):` (line 60) to visit every node in the file
and filter down to just function/class definitions.

**`ast.parse()`**: the stdlib function that takes a source code string and
returns the root `Module` AST node, raising `SyntaxError` if the source
isn't valid Python. Used in **two completely different places** in this
project:
1. `extract_chunks()` (retriever.py line 54) — to parse a target file for
   chunking.
2. `guardrails.py::validate_syntax()` (line 31) — to check that
   LLM-*generated* code is syntactically valid before writing it to disk.
   These are unrelated uses of the same stdlib function for two different
   purposes (chunking vs. validation) — worth being clear about this
   distinction if asked, since it's easy to conflate them.

## Exactly how this project uses AST to chunk repositories

`extract_chunks(file_path)` (retriever.py lines 43-75):
1. Reads the file's full source text.
2. `ast.parse(source)` — if this raises `SyntaxError` (e.g. the file isn't
   valid Python, or is Python 2, or is corrupted), the function returns an
   **empty list** for that file (`except SyntaxError: return []`, line 56) —
   the file is silently skipped, not an error that stops indexing.
3. `source.splitlines()` — the raw source split into a list of lines, so
   line-number ranges can be sliced directly.
4. `ast.walk(tree)` — visits every node; for each `FunctionDef`/
   `AsyncFunctionDef`/`ClassDef`, slices `lines[start:end]` and joins it back
   into a string — this is the chunk's exact source text.
5. Builds one dict per chunk with `file_path`, `symbol_name` (`node.name`),
   `symbol_type` (`type(node).__name__`, i.e. the literal string
   `"FunctionDef"`/`"AsyncFunctionDef"`/`"ClassDef"`), `code`, `start_line`,
   `end_line`.

## Why "split every N lines" would be weaker than AST-based splitting

A fixed-line-count split (e.g. every 20 lines) has no idea where a function
starts or ends — it would frequently:
- Cut a function in half across two chunks, so neither chunk is independently
  understandable or a valid, self-contained thing to hand an LLM.
- Merge the tail of one function with the head of an unrelated next
  function into one meaningless chunk.
- Produce chunk boundaries that shift every time a single line is
  added/removed anywhere earlier in the file, making chunk IDs unstable.

AST-based splitting guarantees every chunk is *exactly* one complete,
syntactically valid function or class — the boundary is defined by the
language's own grammar, not an arbitrary number, and (from the earlier
concept explanation) this is exactly why `DEMO.md` and `ARCHITECTURE.md`
both call this out as a deliberate design choice over line-splitting.

## Limitations of this project's AST chunking (only the ones the actual implementation has)

- **Nested functions/classes**: `ast.walk()` visits *every* node in the
  tree, including functions nested inside other functions/classes and
  methods nested inside classes. This means a class's methods are each
  *also* individually walked and would each independently match the
  `isinstance` check — **but** since a method's `FunctionDef` node's line
  range is a subset of its enclosing `ClassDef`'s line range, **the code
  produces overlapping chunks**: one chunk for the whole class (including
  all its methods) and separate chunks for each of its methods individually.
  This is a real, verifiable behavior of `extract_chunks()` as written — it
  is not deduplicated or restricted to only top-level nodes.
- **Files that fail parsing**: any file with a `SyntaxError` (e.g. Python 2
  syntax, or a file that isn't actually Python despite a `.py` extension) is
  silently skipped — `index_repo()` never surfaces which files were skipped
  or why.
- **Non-Python files**: `index_repo()` only walks `*.py`
  (`Path(repo_path).rglob("*.py")`) — no support for JS, config files,
  markdown, etc.; a bug in a non-Python file could never be retrieved.
- **Very large functions/classes**: no size limit is applied — an enormous
  function becomes one enormous chunk, embedded and retrieved as a single
  (very long) unit; `sentence-transformers` models have an internal input
  token limit, so an extremely long function's embedding may be based on a
  truncated version of it (**not explicitly handled in this code** —
  no chunk-length check or sub-splitting exists here).
- **Comments/docstrings/context**: a chunk's `code` is the *exact* source
  slice by line range, so docstrings and comments *inside* the function/class
  are included (they're part of its line range); however, a comment
  *outside* the function immediately above it (e.g. explaining why the
  function is shaped a certain way) is **not** included, since it falls
  outside `node.lineno`.

---

# PART 6 — VECTOR DATABASE / CHROMADB

**What a normal database is**: software for storing structured records and
efficiently querying them by exact values, ranges, or relationships (e.g.
SQL `WHERE id = 5`) — built around exact/structured matching.

**Why a vector database is different**: it's built around *approximate
nearest-neighbor* search over high-dimensional numeric vectors — "find me
the records whose vector is closest to this one," which a normal relational
index (B-tree, hash index) isn't designed to answer efficiently.

**What is stored**: (per collection, in this project) — the chunk's
embedding vector, its original text (`documents`), a unique `id`, and a
metadata dict.

**Embedding**: the numeric vector itself (see Part 4) — what the nearest-
neighbor search actually operates on.

**Metadata**: structured fields attached to each stored record, used here
purely for *display/context after retrieval* (not for filtering queries —
the code never uses `where=` filters). This project's metadata per chunk is
exactly: `file_path`, `symbol_name`, `symbol_type`, `start_line`, `end_line`
(retriever.py lines 104-113).

**Collection**: a named, logically separate group of vector records within
one ChromaDB store — like a table in a relational database. This project
uses exactly **one** collection, named `"repo_chunks"`
(`COLLECTION_NAME = "repo_chunks"`, line 17).

**Query**: the operation of submitting a vector and asking for the nearest
stored vectors — `collection.query(query_embeddings=..., n_results=top_k)`.

**top-k**: see Part 3 — the count of nearest results to return.

**distance**: the numeric closeness score ChromaDB computes and returns per
result — lower is more similar (see Part 4's caveat on the exact metric not
being explicitly configured in this code).

## Inspecting the actual ChromaDB usage

**`PersistentClient`**: `chromadb.PersistentClient(path=CHROMA_PERSIST_DIR)`
(retriever.py line 34) — this is ChromaDB's *embedded, file-backed* client:
no separate database server process, no network connection; it reads/writes
files directly under the given `path`. `get_client()` lazily constructs this
once as a module-level singleton (`_client` global), same singleton pattern
as `get_embedder()`.

**Collection creation**: `index_repo()` (lines 86-90) first attempts
`client.delete_collection(COLLECTION_NAME)` inside a bare
`try/except Exception: pass` (so it's a no-op, not an error, the very first
time there's no existing collection to delete), then unconditionally calls
`client.create_collection(COLLECTION_NAME)`. **This means every single call
to `index_repo()` fully destroys and rebuilds the collection from scratch** —
confirmed directly by the code, and explicitly called out in the code's own
docstring ("Re-indexing drops the previous collection first so stale chunks
from an earlier version of the repo never linger alongside fresh ones,"
lines 81-83).

**Adding documents/embeddings**: one single batched call —
`collection.add(documents=documents, embeddings=embeddings, ids=ids,
metadatas=metadatas)` (line 115) — not one call per chunk.

**Metadata**: see above — attached per-chunk at `add()` time, returned
per-result at `query()` time via `results.get("metadatas", [[]])[0]`.

**Querying**: `collection.query(query_embeddings=query_embedding,
n_results=top_k)` — returns a dict whose values are lists-of-lists (one
outer list per input query embedding; this project always queries with
exactly one embedding, hence the `[0]` indexing throughout
`retrieve_context`, e.g. `results.get("documents", [[]])[0]`).

**Persistence**: because `PersistentClient` is used (not the in-memory
`chromadb.Client()`), data is written to disk under
`resume_version/chroma_store/` and survives process restarts — confirmed by
inspecting that directory, which contains per-collection-index subfolders
(UUID-named) with `data_level0.bin`, `header.bin`, `length.bin`,
`link_lists.bin` files — these are the on-disk files of the HNSW
(Hierarchical Navigable Small World) approximate-nearest-neighbor index
ChromaDB builds and persists for fast similarity search.

**Local or remote**: entirely **local** — `PersistentClient` never opens a
network connection; everything happens on the local filesystem and in-
process.

**What directory/data is created**: `CHROMA_PERSIST_DIR =
os.path.join(RESUME_VERSION_ROOT, "chroma_store")` (retriever.py line 16) —
created via `os.makedirs(CHROMA_PERSIST_DIR, exist_ok=True)` inside
`get_client()`.

**What happens when the repository is re-indexed**: the *entire* collection
(covering whatever repo was indexed most recently — see below) is deleted
and rebuilt from the newly-walked files; there is no per-repo namespacing
and no incremental "only re-embed changed files" logic — every
`index_repo()` call is a full, from-scratch rebuild of the one shared
collection.

**Important, verified implication — one shared collection across repos**:
because `COLLECTION_NAME` is a fixed constant (`"repo_chunks"`) with no
repo-specific suffix or metadata tag, indexing `library_repo/` after having
indexed `sample_repo/` **replaces** `sample_repo/`'s chunks entirely — the
two repos are never simultaneously searchable. `agent/loop.py::resolve_issue()`
calls `retriever.index_repo(repo_path)` at the start of every single run
(line 33), specifically so the index always matches whichever repo the
*current* run targets — this is what makes `demo.py`'s alternation between
`sample_repo` and `library_repo` correct (each `resolve_issue()` call
re-indexes fresh right before retrieving).

## Simplified representation of one stored record

```json
{
  "id": "a1b2c3d4e5f6...",                         // sha256(file_path::symbol_name::index)[:24]
  "document": "def calculate_average_item_price(cart, prices):\n    total = cart_total(cart, prices)\n    return total / len(cart)  # BUG...",
  "embedding": [0.0123, -0.0456, 0.0789, "... 384 numbers total"],
  "metadata": {
    "file_path": "F:\\...\\sample_repo\\checkout.py",
    "symbol_name": "calculate_average_item_price",
    "symbol_type": "FunctionDef",
    "start_line": 8,
    "end_line": 10
  }
}
```
(the `id` generation formula and field names above are taken directly from
`_chunk_id()`, lines 38-40, and the `metadatas` list comprehension, lines
104-113 — this is not a hypothetical shape, it's what the code literally
constructs.)

---

# PART 7 — AI AGENT + ReAct

**What is an AI agent?** / **Difference between a normal LLM call, a RAG
pipeline, and an agent** / **What is a tool / why tools are needed / tool
registry / tool selection** / **ReAct / Thought / Action / Observation /
iteration** — all defined in Part 2 above (Concepts: AI Agent, Agent vs
normal LLM call, Tool, Tool orchestration, ReAct, Thought/Action/Observation).
This section maps those definitions directly onto the code.

**Why this project is considered agentic**: it doesn't stop at one LLM call.
`run_react_loop()` takes an *action* (writes a patch, runs real tests),
*observes* the real-world result of that action (did pytest pass?), and
*decides* whether to continue based on that observation (retry with the
failure fed back, or stop). This action → observation → decision cycle,
grounded in something outside the LLM's own text (an actual subprocess test
run), is what separates it from "an LLM call in a function."

**A normal LLM call** in this codebase = `call_llm(prompt)` alone: prompt in,
text out, no further action taken automatically.

**A RAG pipeline** in this codebase = retrieval (`retrieve_context` +
`read_file`) feeding into one `call_llm` call — grounded generation, but
still just one request/response if you stopped there.

**An agent** in this codebase = the RAG pipeline wrapped in `run_react_loop`'s
`while budget.can_retry():` loop, which adds tool execution
(`write_patch`, `run_tests`) and observation-driven retries on top of RAG.

## Every tool available to the agent

All four live in `agent/tools.py`, collected in the `TOOLS` dict (lines
52-57), and are the **entire** action surface `run_react_loop` uses — it
never calls any other function to interact with the filesystem, the index,
or the test suite.

### `retrieve_context`

- **Purpose**: find the code chunks most semantically relevant to the bug
  description.
- **Inputs**: `query: str`, `top_k: int = 3`.
- **Outputs**: `List[Dict]` — each dict has `code`, `file_path`,
  `symbol_name`, `symbol_type`, `distance`.
- **Actual implementation**: a one-line wrapper —
  `return retriever.retrieve_context(query, top_k=top_k)` (tools.py lines
  20-22).
- **Who calls it**: `run_react_loop`, once, at the very start of every run
  (line 197) — not re-called on retries.
- **Why the agent needs it**: without it, the LLM would have no way to know
  *which* file(s) in a potentially large repo are relevant to the bug.
- **Risks**: wrong/irrelevant chunks silently misdirect the whole rest of the
  run (see Part 3 §19).
- **Guardrails around it**: none specific — it's read-only (no filesystem
  writes), so it poses no write-safety risk; its main risk is retrieval
  *quality*, not safety.

### `read_file`

- **Purpose**: read a file's full, current contents from disk.
- **Inputs**: `path: str`.
- **Outputs**: `str` (the file's full text).
- **Actual implementation**: a plain `open(path, "r", encoding="utf-8").read()`
  (tools.py lines 25-28) — no path restriction at all in this function
  itself.
- **Who calls it**: `run_react_loop`, once per unique retrieved `file_path`
  (line 215), wrapped in a `try/except OSError` so an unreadable file doesn't
  crash the whole run (lines 214-217).
- **Why the agent needs it**: retrieval only returns isolated function/class
  fragments — the LLM needs the complete file (imports, sibling functions,
  module constants) to write a correct, complete patch (see Part 3 §17).
- **Risks**: `read_file` itself has **no path whitelist** — unlike
  `write_patch`, it is not guarded against reading arbitrary paths. In
  practice this is low-risk because its only caller passes paths that came
  from `retrieve_context`'s own metadata (i.e. paths already indexed *from*
  the target repo), not user- or LLM-supplied paths.
- **Guardrails around it**: **none** — this is a deliberate asymmetry worth
  knowing: reads are unguarded, writes are guarded (see Part 9).

### `write_patch`

- **Purpose**: write LLM-generated code to disk, but only after passing
  safety checks.
- **Inputs**: `path: str`, `new_code: str`, `repo_root: str`.
- **Outputs**: `Tuple[bool, str]` — `(success, message)`.
- **Actual implementation**: `return
  validate_and_write_patch(path, new_code, repo_root)` (tools.py lines
  31-33) — **a pure delegation to `guardrails.py`**; `tools.py` itself
  contains zero write logic.
- **Who calls it**: `run_react_loop`, once per attempt, with
  `parsed["file_path"]`/`parsed["code"]` from the LLM's parsed response and
  the run's `repo_path` as `repo_root` (line 263).
- **Why the agent needs it**: it's the only way an LLM-proposed fix actually
  becomes a real file change.
- **Risks**: this is the single highest-risk tool — it's the only one that
  mutates the filesystem based on model output.
- **Guardrails around it**: **all** of them — path whitelist + AST syntax
  validation, both inside `guardrails.validate_and_write_patch` (see Part 9)
  — `write_patch` cannot bypass these; there is no alternate code path to
  disk.

### `run_tests`

- **Purpose**: objectively check whether the current state of the repo
  passes its test suite (i.e. whether the patch actually worked).
- **Inputs**: `repo_path: str`, `timeout: int = TEST_TIMEOUT_SECONDS` (60).
- **Outputs**: `Tuple[bool, str]` — `(passed, combined_stdout_plus_stderr)`.
- **Actual implementation**: `subprocess.run([sys.executable, "-m", "pytest",
  str(repo_path), "-v"], capture_output=True, text=True, timeout=timeout,
  shell=False)`, returning `(result.returncode == 0, output)`; a
  `subprocess.TimeoutExpired` is caught and converted to `(False, "Test run
  timed out after {timeout}s: {e}")` (tools.py lines 36-49).
- **Who calls it**: `run_react_loop`, once per attempt, immediately after a
  successful `write_patch` (line 273) — **not called at all** if
  `write_patch` failed that attempt (guardrail rejection or parse error).
- **Why the agent needs it**: it's the only *ground-truth* signal in the
  whole loop — everything upstream of it (retrieval, the LLM's plan) is a
  guess until real tests confirm or refute it.
- **Risks**: an infinite loop in a bad patch could hang the subprocess
  forever; a malicious `repo_path` could enable shell injection if built
  into a shell command string.
- **Guardrails around it**: explicit `timeout=` (bounds hang risk) and
  `shell=False` with an argument list, not a shell string (eliminates shell
  injection as an attack surface entirely) — see Part 9 for the full
  breakdown.

## The exact ReAct loop in `planner_agent.py::run_react_loop`

Structure (lines 191-299), in order:

1. **Thought** (hardcoded narration) + **Action**: call `retrieve_context`
   once (lines 196-205).
2. **Thought** + **Action**: `read_file` every unique file path retrieval
   pointed at (lines 207-219) — happens **once**, before the retry loop
   begins, not repeated on each retry.
3. Enter `while budget.can_retry():` (line 225) — this is the loop's
   iteration bound, delegated entirely to `agent/guardrails.py::RunBudget`
   (see Part 9).
4. Each iteration: `budget.record_attempt()`, then **Thought** ("Attempt
   N..."), **Action** (`call_llm(prompt)`) — `prompt` includes
   `last_failure` from the *previous* iteration if this isn't the first
   attempt.
5. **On LLM failure** (`RuntimeError` from `call_llm`, meaning every
   provider/model failed): record `status: "llm_error"`, append to history,
   and `break` out of the loop entirely — **this is not retried**, unlike a
   parse error or guardrail rejection.
6. **On parse failure** (`PatchParseError` from
   `parse_structured_response`): set `last_failure` to a message describing
   the parse error, record `status: "parse_error"`, and `continue` to the
   next loop iteration (still consuming one of the limited attempts).
7. **On success parsing**: call `write_patch`. If the guardrail rejects it
   (`write_ok is False`): set `last_failure` to the guardrail's rejection
   message, record `status: "guardrail_rejected"`, `continue`.
8. **If the write succeeded**: call `run_tests`. If tests pass: set
   `final_status = "success"`, capture `final_patch = {"file", "code"}`, and
   `break`. If tests fail: set `last_failure = test_output` (the *entire*
   captured pytest output, later truncated to its last 2000 chars when
   stored), record `status: "tests_failed"`, and loop again (no explicit
   `continue` needed — it's the end of the loop body).
9. **Loop exit**: either a `break` (success, LLM error) or
   `budget.can_retry()` becoming `False` (attempts exhausted or wall-clock
   timeout reached) — in the latter case `final_status` remains its initial
   value `"failed"`.
10. Returns `{"status", "attempts", "final_patch", "history"}`.

---

# PART 8 — LLM FLOW

**Gemini**: the primary LLM provider, accessed via Google's official
`google-genai` SDK. Client constructed in `_get_gemini_client()`
(planner_agent.py lines 41-51): `genai.Client(api_key=GEMINI_API_KEY,
http_options=types.HttpOptions(timeout=LLM_CALL_TIMEOUT_SECONDS * 1000))` —
note the explicit HTTP-level timeout, in milliseconds.

**Groq**: the fallback LLM provider, accessed via the official `groq` SDK.
Client constructed in `_get_groq_client()` (lines 54-60): `Groq(api_key=
GROQ_API_KEY, timeout=LLM_CALL_TIMEOUT_SECONDS)`.

**SDKs**: `google-genai` (Apache-2.0) and `groq` (Apache-2.0) — both official,
both listed in `requirements.txt` and `LIBRARIES.md`.

**Model names actually used** (from the code, not assumed):
- `GEMINI_MODELS = ["gemini-3-flash-preview", "gemini-3.1-flash-lite"]`
  (planner_agent.py line 29) — tried **in this order**.
- `GROQ_MODEL = "llama-3.3-70b-versatile"` (line 30).

  **IMPORTANT**: these are exactly what the code specifies today. Model
  names/availability at any LLM provider can change over time — if you're
  asked about this live, read them straight from
  `agent/planner_agent.py` rather than reciting from memory, since a
  provider could rename or retire a model after this document was written.

**Fallback mechanism**: implemented entirely inside `call_llm()` (lines
63-93) — see Part 2's Concept: model fallback for the two-layer breakdown
(within-Gemini model fallback, then Gemini→Groq provider fallback). Errors
from every failed attempt are collected in an `errors` list and only raised
together if *everything* failed (line 93).

**API keys**: read from environment variables `GeminiAPI` / `GroqAPI` (see
Part 2's Concept: environment variables) — **not** the more conventional
`GEMINI_API_KEY`/`GROQ_API_KEY` names; this is a specific detail of this
project's own `.env` contract.

**Timeout**: two independent timeout layers:
1. **Client-side, per LLM call**: `LLM_CALL_TIMEOUT_SECONDS = 60` (line 35),
   applied via each SDK client's own `timeout` configuration. The code's own
   comment explains why this exists specifically: `RunBudget` (guardrails.py)
   only checks the wall-clock budget *between* attempts, so without a
   per-call timeout, a single hung network request could block past the
   run's overall time budget (lines 32-35).
2. **Run-level, across all attempts**: `RunBudget.timeout_seconds` (see Part
   9) — checked by `can_retry()` before starting a new attempt, not
   mid-call.

**Prompt construction**: `build_prompt()` (lines 131-159), templated via
`PATCH_PROMPT_TEMPLATE` (lines 96-128) — see Part 3 for the exact
step-by-step assembly (bug description, retrieved symbols list, full file
contents, optional failure block).

**Structured response**: the prompt (lines 117-127) demands an exact format:
```
PLAN:
<one or two sentence natural-language repair plan>

FILE:
<the single file path to modify, exactly as shown above>

CODE:
<the FULL corrected source code for that file - the entire file content, not a diff>
END_CODE
```
with an explicit instruction: "no extra commentary outside it and no
markdown formatting."

**PLAN**: a short natural-language description of the intended fix — stored
in the report as `attempt_record["plan"]` and shown in `demo.py`'s narration
(`print(f"plan: {inp.get('plan')}")`).

**FILE**: the single target file path the LLM is choosing to modify — this
is model-generated *text*, which is exactly why it is never trusted as a
literal filesystem path without the guardrail check (Part 9).

**CODE**: the LLM's claimed *full* corrected file contents (not a diff) —
this is a deliberate simplification: applying "the whole file" avoids
needing any diff-parsing/patch-application logic, at the cost of a larger
prompt and response and the risk of the model silently dropping unrelated
code it wasn't supposed to touch (mitigated only by the prompt's own
instruction to "copy the file's full current contents exactly, then apply
the MINIMAL change" — a prompt-level ask, not a mechanically enforced one).

**Response parsing**: `parse_structured_response(text)` (lines 166-188) —
first strips literal `"**"` markdown-bold markers (`cleaned =
text.replace("**", "")`), then uses three regexes with `re.DOTALL` to pull
out the `PLAN`, `FILE`, and `CODE` sections between the literal delimiter
words. If any of the three regexes fails to match, it raises
`PatchParseError`. It also strips a leading/trailing markdown code fence
from the `CODE` section if the model wrapped it in one anyway (lines
181-183), and rejects (raises `PatchParseError`) if any parsed section is
empty after stripping whitespace (lines 185-186).

**Error handling**: two distinct failure categories are handled completely
differently by `run_react_loop`:
- `RuntimeError` from `call_llm` (every provider/model failed) → the whole
  loop **stops** (`break`), no retry.
- `PatchParseError` from `parse_structured_response` (got a response, but
  couldn't parse it into PLAN/FILE/CODE) → the loop **retries**, with the
  parse error message fed back as `last_failure` for the next prompt.

## The complete LLM lifecycle, traced through the actual code

```
Python code (run_react_loop)
  │
  ▼
build_prompt(bug_description, context, file_contents, last_failure)
  │   -- assembles bug text + retrieved symbols + full file contents
  │      + (on retry) the previous pytest failure output
  ▼
call_llm(prompt)
  │   -- tries gemini-3-flash-preview, then gemini-3.1-flash-lite,
  │      then Groq's llama-3.3-70b-versatile, in that order
  ▼
LLM response (raw text, ideally in PLAN:/FILE:/CODE: format)
  │
  ▼
parse_structured_response(text)
  │   -- regex-extracts plan / file_path / code; raises PatchParseError
  │      if any section is missing or empty
  ▼
extract plan / file / code  ->  {"plan": ..., "file_path": ..., "code": ...}
  │
  ▼
TOOLS["write_patch"](file_path, code, repo_path)
  │   -- delegates to guardrails.validate_and_write_patch (Part 9)
  ▼
patch written to disk (or rejected, with a message fed back as last_failure)
```

## What happens if Gemini fails

Concretely, per the actual code:
- If `_get_gemini_client()` returns `None` (no `GeminiAPI` key set), the
  `if gemini_client is not None:` block (line 72) is simply skipped — no
  error, straight to trying Groq.
- If the client exists but every model in `GEMINI_MODELS` raises an
  exception (e.g. quota exhausted, model retired, network error), each
  exception is appended to `errors` and the loop moves to the next model,
  then to Groq — Gemini failing does **not** raise immediately; it only
  contributes an error message that's included in the final `RuntimeError`
  **if Groq also fails**.
- If Groq then succeeds, `call_llm` returns normally with
  `provider: "groq"` — the caller (`run_react_loop`) has no special-case
  logic for "Gemini failed" at all; it only ever sees a successful
  `{"text", "provider", "model"}` result or a `RuntimeError` if literally
  everything failed. `DEMO.md` explicitly instructs presenters to narrate
  this transition live ("there's the fallback kicking in, Groq's picking
  this up now") rather than treating it as an error.

---

# PART 9 — GUARDRAILS / SECURITY

## Why this needs a strong explanation

**1. Why LLM-generated code is dangerous**: an LLM's output is *unvalidated
text* — it can be syntactically broken, target the wrong file, or (in
principle, from a hostile or badly-poisoned prompt/retrieval context) name a
path outside the intended project. Treating that text as trustworthy input to
a filesystem write or a shell command is exactly the class of mistake that
turns "AI wrote some code" into "AI wrote to a file/ran a command it
shouldn't have."

**2. What could go wrong without guardrails**: broken files left on disk,
files written outside the target repo, an unbounded number of retries
burning through a rate-limited API quota, a run that never terminates.

**3. Path traversal**: an attacker- or hallucination-supplied path like
`../../../etc/passwd` (or, on Windows, an absolute path like
`C:\Windows\System32\...`) that "escapes" the intended directory when
resolved. This project's `FILE:` field is LLM-generated text — exactly the
kind of untrusted input path traversal checks exist for.

**4. Invalid syntax**: a truncated or malformed LLM completion (cut off
mid-generation, or wrapped oddly) that isn't valid Python — if written to
disk unchecked, it breaks the entire file (and therefore every test that
imports it) with a `SyntaxError`, which looks structurally identical to "the
fix is wrong" without a specific check for it.

**5. Infinite retry**: without a hard cap, a persistently-wrong LLM (or a
bug description that isn't actually fixable, e.g. it describes intended
behavior) would retry forever, and since each attempt is a real, metered API
call, would also exhaust a free-tier daily quota on one stuck run.

**6. Long-running LLM calls**: a hung network request to Gemini/Groq that
never returns would block the whole run indefinitely if nothing time-boxes
it individually.

**7. Hanging tests**: an LLM-generated patch that (accidentally or as a
by-product of a bad fix) introduces an infinite loop would hang the pytest
subprocess forever if it isn't given a timeout.

**8. Shell injection**: if the test-runner command were built as a shell
string (e.g. `f"pytest {repo_path}"` run with `shell=True`), a `repo_path`
containing shell metacharacters (`; rm -rf ...`, backticks, `$(...)`) would
be interpreted by the shell instead of treated as a literal path argument.

**9. Why `shell=False` matters**: with `shell=False` and an **argument
list** (not a single command string), the OS execs the program directly —
there is no shell in the loop to parse/interpret metacharacters in any
argument at all, so there is no injection surface to exploit in the first
place, regardless of what characters `repo_path` contains.

## Every actual guardrail in this project

### Path whitelist — `is_path_within_repo()` (guardrails.py lines 16-25)

**WHAT IT PROTECTS AGAINST**: the LLM's `FILE:` field (untrusted,
model-generated text) being used as a raw filesystem write target that could
resolve outside the intended repo.

**HOW THE CODE IMPLEMENTS IT**: `os.path.abspath()` both the candidate path
and `repo_root`, then `os.path.commonpath([repo_root_abs, target_abs])` and
checks it equals `repo_root_abs` exactly. A `ValueError` from `commonpath`
(e.g. paths on different Windows drives, which are inherently incomparable)
is caught and treated as **not** within the repo (`return False`) — a
fail-closed default, not fail-open.

**WHAT WOULD HAPPEN WITHOUT IT**: `validate_and_write_patch` would happily
`open(path, "w")` any path the LLM named, anywhere the OS user running the
process has write access to.

### AST syntax validation — `validate_syntax()` (guardrails.py lines 28-34)

**WHAT IT PROTECTS AGAINST**: a syntactically broken LLM completion (a
truncated response, a stray leftover markdown fence, mid-generation cutoff)
ever being written to disk.

**HOW THE CODE IMPLEMENTS IT**: `ast.parse(code)` inside a `try/except
SyntaxError` — parse success means valid syntax; any `SyntaxError` returns
`(False, str(e))` with the actual parser error message.

**WHAT WOULD HAPPEN WITHOUT IT**: a broken write would leave the target
file, and therefore anything that imports it, permanently un-importable —
every subsequent test run (for this bug *and* any other unrelated bug in the
same repo) would fail with a raw `SyntaxError` instead of a clean,
attributable assertion failure, with no structural signal telling the loop
"the patch itself was invalid" versus "the fix logic was wrong."

### Hard retry cap — `RunBudget.max_retries` (guardrails.py lines 12, 58-76)

**WHAT IT PROTECTS AGAINST**: unbounded retries, regardless of what a caller
(an API request body, or a CLI argument) asks for.

**HOW THE CODE IMPLEMENTS IT**: `MAX_RETRIES = 3` (module-level constant);
`RunBudget.__init__` sets `self.max_retries = min(max_retries, MAX_RETRIES)`
— so a request body with `"max_retries": 999` still only ever gets 3
attempts; `can_retry()` returns `False` once `self.attempts >=
self.max_retries`. Directly tested by
`tests/test_agent.py::test_retry_cap_never_exceeds_guardrail_max_even_if_caller_asks_for_more`.

**WHAT WOULD HAPPEN WITHOUT IT**: a persistently-wrong LLM, or a bug
description that's simply not fixable as stated, would retry forever, and
since each attempt is a real network call to a rate-limited free-tier API,
would exhaust the daily quota on a single stuck run.

### Wall-clock timeout — `RunBudget.timeout_seconds` (guardrails.py lines 13, 65, 74-75, 81-82)

**WHAT IT PROTECTS AGAINST**: the retry-count cap alone bounds *attempts*,
not *time* — three attempts that each hang for an hour is still an unbounded
wait.

**HOW THE CODE IMPLEMENTS IT**: `WALL_CLOCK_TIMEOUT_SECONDS = 300` (5
minutes) default; `RunBudget.__init__` records `self._start_time =
time.monotonic()`; `can_retry()` also returns `False` once
`(time.monotonic() - self._start_time) >= self.timeout_seconds` — checked
*between* attempts, not interrupting a call already in progress. This is why
`LLM_CALL_TIMEOUT_SECONDS` (Part 8) exists as a *separate*, per-call
guardrail — a single hung request could otherwise outlast the whole run's
budget before `can_retry()` ever gets a chance to check it again.

**WHAT WOULD HAPPEN WITHOUT IT**: a slow or degraded LLM provider response
(one that eventually returns, just very slowly) could keep a "bounded"
3-attempt run running indefinitely in real wall-clock time.

### Subprocess timeout + never `shell=True` — `run_tests()` (agent/tools.py lines 36-49)

**WHAT IT PROTECTS AGAINST — two distinct things**:
1. **Hung test runs**: an LLM-generated patch that introduces an infinite
   loop would hang the pytest subprocess forever with no timeout.
2. **Shell injection**: `repo_path` is caller-controlled (it comes straight
   from the API request body via `main.py`, and ultimately could be
   influenced by user input to the HTTP API).

**HOW THE CODE IMPLEMENTS IT**: `subprocess.run([sys.executable, "-m",
"pytest", str(repo_path), "-v"], capture_output=True, text=True,
timeout=timeout, shell=False)` — an explicit `timeout=` argument turns a
hang into a catchable `subprocess.TimeoutExpired`; passing an **argument
list** with `shell=False` (also Python's own default, made explicit here)
means the OS never invokes a shell to interpret the string at all.

**WHAT WOULD HAPPEN WITHOUT IT**: (1) a broken patch's infinite loop would
wedge the subprocess (and effectively the whole run) forever; (2) a
`repo_path` like `"; rm -rf / #"` run through a shell-interpreted command
string would execute that injected command instead of being treated as a
literal (if invalid) path.

## Security guardrails vs. reliability guardrails vs. operational limits

| Guardrail | Category |
|---|---|
| Path whitelist (`is_path_within_repo`) | **Security** — prevents writes escaping the intended boundary |
| `shell=False` in `run_tests` | **Security** — eliminates shell injection surface |
| AST syntax validation (`validate_syntax`) | **Reliability** — prevents a broken write from corrupting the repo's importability |
| Subprocess timeout (`TEST_TIMEOUT_SECONDS`) | **Reliability** — prevents a hung test run from wedging the process |
| LLM call timeout (`LLM_CALL_TIMEOUT_SECONDS`) | **Reliability** — prevents one hung network call from blocking past the run budget |
| Hard retry cap (`RunBudget.max_retries`, clamped to 3) | **Operational limit** — bounds cost/quota usage regardless of caller input |
| Wall-clock timeout (`RunBudget.timeout_seconds`) | **Operational limit** — bounds total run duration |

**IMPORTANT distinction to be able to say out loud**: path whitelisting and
`shell=False` stop the system from doing something *unsafe*; AST validation
and the two timeouts stop it from doing something *broken/stuck*; the retry
cap and wall-clock timeout stop it from doing something *unbounded/costly*.
All three categories are real, but they answer different questions — "can
this hurt something outside its lane," "can this get stuck," and "can this
run forever/cost unboundedly."

---

# PART 10 — COMPLETE FILE-BY-FILE EXPLANATION

### `main.py`

**Purpose:** Expose the pipeline over HTTP via FastAPI, with no business
logic of its own.

**Why this file exists:** to give the pipeline (which already works fully
standalone via CLI) an HTTP interface usable from Swagger UI or any HTTP
client, per the project's REST-API resume claim.

**Main classes/functions:**

| Function/Class | What it does |
|---|---|
| `IndexRepoRequest(BaseModel)` | Pydantic model: `repo_path: str` |
| `ResolveIssueRequest(BaseModel)` | Pydantic model: `repo_path: str`, `bug_description: str`, `max_retries: int = 2` |
| `root()` | `GET /` — returns a static welcome message |
| `index_repo_endpoint(req)` | `POST /index-repo` — validates `repo_path` is a real directory, calls `retriever.index_repo`, returns the chunk count |
| `resolve_issue_endpoint(req)` | `POST /resolve-issue` — validates `repo_path`, calls `agent.loop.resolve_issue`, returns the full report dict |
| `get_report(run_id)` | `GET /report/{run_id}` — reads `reports/{run_id}.json` off disk directly, 404s if missing |

**Dependencies:** `fastapi`, `pydantic` (via fastapi), `agent.retriever`,
`agent.loop`.

**Called by:** `uvicorn` (the ASGI server), and through it, any HTTP client.

**Calls:** `agent.retriever.index_repo`, `agent.loop.resolve_issue`,
`agent.loop.REPORTS_DIR`.

**Input:** JSON HTTP request bodies (validated by Pydantic).

**Output:** JSON HTTP responses.

**Important implementation details:** every route is a thin, ≤3-line
delegation to an already-independently-runnable function — there is no logic
here that only exists at the API layer, other than the `os.path.isdir`
existence check and translating that into an `HTTPException(400, ...)`.

**Potential interview questions:** Is `/resolve-issue` synchronous/blocking?
(Yes — see Part 2's REST API concept.) Why validate `repo_path` here instead
of inside `resolve_issue`? (Keeps the 400-vs-500 HTTP semantics at the API
boundary, where they belong, rather than baking HTTP status codes into the
CLI-reusable core logic.)

**One-line explanation I can say:** "`main.py` is a thin FastAPI wrapper —
three real routes, each just calling into `agent/`, with zero business logic
of its own."

---

### `agent/retriever.py`

**Purpose:** Turn a target repo into a searchable index of AST-chunked,
embedded code, and turn a bug description into the top-k most relevant
chunks of it.

**Why this file exists:** it's the only file in the whole codebase that
imports `chromadb` or `sentence_transformers` — isolating the RAG/vector-
store implementation so nothing else needs to know embeddings or ChromaDB
exist (per the module's own design rationale in `ARCHITECTURE.md`).

**Main classes/functions:**

| Function/Class | What it does |
|---|---|
| `get_embedder()` | Lazily constructs/returns a singleton `SentenceTransformer("all-MiniLM-L6-v2")` |
| `get_client()` | Lazily constructs/returns a singleton `chromadb.PersistentClient` pointed at `chroma_store/` |
| `_chunk_id(file_path, symbol_name, index)` | Deterministic chunk ID via `sha256(...)[:24]` |
| `extract_chunks(file_path)` | Parses one file with `ast`, returns one dict per function/class node |
| `index_repo(repo_path)` | Drops+rebuilds the ChromaDB collection from every `.py` file under `repo_path` |
| `retrieve_context(bug_description, top_k=3)` | Embeds the query, returns the top-k nearest chunks |

**Dependencies:** `chromadb`, `sentence_transformers`, stdlib `ast`,
`hashlib`, `os`, `pathlib`.

**Called by:** `agent/tools.py` (wraps `retrieve_context`), `agent/loop.py`
(`index_repo` at the start of every `resolve_issue` run), `main.py`
(`index_repo` for `POST /index-repo`), `tests/test_agent.py`.

**Calls:** `chromadb.PersistentClient`, `SentenceTransformer`, `ast.parse`,
`ast.walk`.

**Input:** a repo path (for indexing) or a natural-language string (for
retrieval).

**Output:** an indexed-chunk count (`index_repo`) or a list of ranked chunk
dicts (`retrieve_context`).

**Important implementation details:** the collection is **fully rebuilt**
every `index_repo()` call (Part 6); embeddings are computed once, batched,
outside of ChromaDB, then handed to it pre-computed; both the embedder and
the DB client are lazy module-level singletons.

**Potential interview questions:** Why lazy singletons instead of loading at
import time? (Avoids paying the model-load/DB-connect cost for code paths
that never actually retrieve — e.g. importing `agent.tools` for
`run_tests` alone.) What if two repos are indexed back to back? (The second
replaces the first — Part 6.)

**One-line explanation I can say:** "This is the RAG module — the only file
that knows about embeddings or ChromaDB, turning source files into searchable
vectors and a bug description into the code most likely relevant to it."

---

### `agent/tools.py`

**Purpose:** the explicit, named action surface (`TOOLS` dict) the ReAct
loop is allowed to use.

**Why this file exists:** to make "tool orchestration" a structural,
inspectable fact about the code (a lookup table of named functions) rather
than an informal description of ad-hoc function calls scattered through the
loop.

**Main classes/functions:**

| Function/Class | What it does |
|---|---|
| `retrieve_context(query, top_k=3)` | Thin wrapper over `retriever.retrieve_context` |
| `read_file(path)` | Plain `open(...).read()` |
| `write_patch(path, new_code, repo_root)` | Thin wrapper over `guardrails.validate_and_write_patch` |
| `run_tests(repo_path, timeout=60)` | Runs `pytest` via `subprocess.run`, returns `(passed, output)` |
| `TOOLS` | `dict[str, Callable]` mapping tool name → function |

**Dependencies:** `agent.retriever`, `agent.guardrails`, stdlib
`subprocess`, `sys`, `os`.

**Called by:** `agent/planner_agent.py::run_react_loop`, which looks every
tool up via `TOOLS["..."]` rather than calling these functions directly by
name.

**Calls:** `retriever.retrieve_context`, `guardrails.validate_and_write_patch`,
`subprocess.run`.

**Input:** varies per tool (query string, file path, code + path, repo
path).

**Output:** varies per tool — see Part 7's per-tool breakdown.

**Important implementation details:** `write_patch` contains **zero** write
logic itself — it is a pure delegation, which is what makes "an LLM patch is
never written directly" a structural guarantee instead of a convention every
caller has to remember. `read_file` has no path guard at all (asymmetric
with `write_patch` — see Part 7).

**Potential interview questions:** Why a dict instead of calling these
functions directly? (Lets a future tool be added/swapped without touching
the loop's control flow — stated directly in `ARCHITECTURE.md`.) Is
`read_file` guarded the same way `write_patch` is? (No — see Part 7's
explicit callout of this asymmetry.)

**One-line explanation I can say:** "Four named tools in a lookup dict —
this is the entire action surface the agent has; nothing else in the loop
touches the filesystem, the index, or a subprocess directly."

---

### `agent/guardrails.py`

**Purpose:** the single, auditable, dependency-free boundary between "the
LLM said to do X" and "X actually happens."

**Why this file exists:** to let every write path and every retry decision
be reasoned about — and unit-tested — completely independently of the LLM,
the retriever, or FastAPI (stated directly in `ARCHITECTURE.md`'s rationale
for this module).

**Main classes/functions:**

| Function/Class | What it does |
|---|---|
| `is_path_within_repo(path, repo_root)` | Path-whitelist check via `os.path.commonpath` |
| `validate_syntax(code)` | `ast.parse` wrapped as a boolean validity check |
| `validate_and_write_patch(path, new_code, repo_root)` | The only function in the codebase allowed to write an LLM patch to disk |
| `RunBudget` | Tracks attempt count (clamped to `MAX_RETRIES=3`) and wall-clock elapsed time |

**Dependencies:** stdlib only — `ast`, `os`, `time`. **Deliberately zero**
dependencies on any other file in this project.

**Called by:** `agent/tools.py` (`write_patch`), `agent/loop.py` and
`agent/planner_agent.py` (construct/consume `RunBudget`),
`tests/test_agent.py` (tests everything here directly).

**Calls:** nothing else in this project.

**Input:** a path + code + repo root (for the write path), or budget
parameters (for `RunBudget`).

**Output:** `(bool, message)` tuples, or budget state via `can_retry()`.

**Important implementation details:** `MAX_RETRIES = 3` and
`WALL_CLOCK_TIMEOUT_SECONDS = 300` are hardcoded module constants — the hard
cap is enforced with `min(max_retries, MAX_RETRIES)` **inside `__init__`**,
so it can't be bypassed by any caller-supplied value.

**Potential interview questions:** Why is this its own module instead of
being folded into `tools.py`? (So "can this write actually happen" doesn't
require reading orchestration code to answer — stated directly in
`ARCHITECTURE.md`.) Is the retry cap enforced anywhere else too, redundantly?
(No — this is the single source of truth; `run_react_loop` only ever checks
`budget.can_retry()`.)

**One-line explanation I can say:** "This is the one file with zero
dependencies on the rest of the project — every safety and retry-limit
guarantee in the system traces back to this module."

---

### `agent/planner_agent.py`

**Purpose:** everything about turning "a bug description + retrieved code"
into "an LLM-proposed, tested, possibly-retried patch."

**Why this file exists:** it's the only file that knows an LLM exists —
`loop.py`/`main.py` only ever see "run the loop, get back a status and a
history," never which provider answered or how the response was parsed
(stated directly in `ARCHITECTURE.md`).

**Main classes/functions:**

| Function/Class | What it does |
|---|---|
| `_get_gemini_client()` / `_get_groq_client()` | Lazy singleton SDK clients with explicit timeouts |
| `call_llm(prompt)` | Tries every Gemini model, then Groq; returns `{"text","provider","model"}` or raises |
| `PATCH_PROMPT_TEMPLATE` / `build_prompt(...)` | The structured prompt format + assembly |
| `PatchParseError` | Custom exception for an unparseable LLM response |
| `parse_structured_response(text)` | Regex-parses `PLAN:`/`FILE:`/`CODE:` |
| `run_react_loop(repo_path, bug_description, budget)` | The full ReAct loop |

**Dependencies:** `agent.guardrails.RunBudget`, `agent.tools.TOOLS`,
`google-genai`, `groq`, `python-dotenv`, stdlib `re`.

**Called by:** `agent/loop.py::resolve_issue`.

**Calls:** the Gemini/Groq SDKs, `TOOLS[...]` (all four tools).

**Input:** `repo_path`, `bug_description`, a `RunBudget`.

**Output:** `{"status", "attempts", "final_patch", "history"}`.

**Important implementation details:** see Part 7/Part 8 for the full
loop/LLM breakdown; note especially that an `LLM_CALL_TIMEOUT_SECONDS`
client-side timeout exists specifically because `RunBudget` only checks
between attempts, not during one.

**Potential interview questions:** Why is report-writing *not* in this file?
(So the single-attempt-cycle logic doesn't get tangled with run-level
bookkeeping — that's `loop.py`'s job, per `ARCHITECTURE.md`.) What happens on
a parse error vs. an LLM error? (Parse error retries; total LLM failure
stops the loop entirely — see Part 7.)

**One-line explanation I can say:** "This is the ReAct loop and the only
file that talks to an LLM — retrieval happens elsewhere, guardrails happen
elsewhere, this file just orchestrates asking, checking, and retrying."

---

### `agent/loop.py`

**Purpose:** the single entry point every caller (API, CLI, `demo.py`) uses
to actually resolve an issue end-to-end and get a durable artifact out of it.

**Why this file exists:** so the FastAPI layer and the CLI layer are
behaviorally identical — both just call `resolve_issue` and get back the
same dict (per `ARCHITECTURE.md`).

**Main classes/functions:**

| Function/Class | What it does |
|---|---|
| `resolve_issue(repo_path, bug_description, max_retries=2)` | Generates a `run_id`, re-indexes the repo, builds a `RunBudget`, runs `run_react_loop`, assembles + persists a JSON report |

**Dependencies:** `agent.retriever`, `agent.guardrails` (`RunBudget`,
`WALL_CLOCK_TIMEOUT_SECONDS`), `agent.planner_agent.run_react_loop`, stdlib
`json`, `time`, `uuid`.

**Called by:** `main.py`'s `POST /resolve-issue`, `demo.py`, `python -m
agent.loop` from the CLI.

**Calls:** `retriever.index_repo`, `run_react_loop`.

**Input:** `repo_path`, `bug_description`, `max_retries`.

**Output:** the full report dict, also written to
`reports/{run_id}.json`.

**Important implementation details:** `run_id = uuid.uuid4().hex[:12]` — a
random 12-hex-character ID, not derived from the bug/repo; `resolve_issue`
**always** re-indexes the repo first (line 33), every single call, described
in the code's own comment as "idempotent and cheap for a small demo repo" —
worth knowing as a scalability note (Part 16).

**Potential interview questions:** Why re-index on every call instead of
only when the repo changed? (Simplicity/correctness for this project's scope
— guarantees the index always matches the repo's current state — at the cost
of redundant work on a large repo; see Part 16.) What if writing the report
file fails? (**Not handled** — no try/except around the `open(...)` write; an
`OSError` there would propagate up uncaught.)

**One-line explanation I can say:** "This is the one function every entry
point calls — it's what turns 'run the ReAct loop' into 'run it, and leave a
permanent, timestamped JSON record of exactly what happened.'"

---

### `demo.py`

**Purpose:** a single, narratable command that runs 4 real bugs (2 per
fixture repo) end-to-end for a live presentation, printing a
human-readable Thought/Action/Observation trace as it goes.

**Why this file exists:** `sample_repo/` and `library_repo/` each seed
*multiple independent* bugs; `run_tests()` checks a repo's *entire* suite
(Part 8/Part 24), so demoing one bug against either repo unmodified would
report `"failed"` even for a correct patch, because the *other* seeded bugs'
tests are still red. `demo.py` solves this by operating on disposable
`demo_workspace_*/` copies and resetting every module file except the one
holding the bug currently being demoed to its known-correct source
(`_isolate_bug`), so only that bug's test(s) can fail.

**Main classes/functions:**

| Function/Class | What it does |
|---|---|
| `SAMPLE_REPO_FIXED_SOURCES` / `LIBRARY_REPO_FIXED_SOURCES` | Hardcoded known-correct source for every module file in each fixture |
| `SAMPLE_REPO_BUGS` / `LIBRARY_REPO_BUGS` | The specific bugs demoed, with their descriptions and buggy file |
| `_fresh_workspace(sample_dir, workspace_dir)` | Recreates a disposable copy of the fixture |
| `_isolate_bug(...)` | Resets every file except the one bug's buggy file to its fixed source |
| `_narrate_history(history)` | Pretty-prints a run's ReAct history to the console |
| `run_demo_bug(repo, bug)` | Isolates + resolves one bug, prints the outcome |
| `run_repo_demo(repo)` | Runs all of one repo's demo bugs |
| `main()` | Runs both repos' demos in sequence |

**Dependencies:** `agent.loop.resolve_issue`, stdlib `os`, `shutil`.

**Called by:** a human, directly (`python demo.py`).

**Calls:** `resolve_issue`.

**Input:** none (all bugs/fixtures are hardcoded in this file).

**Output:** console narration; leaves `demo_workspace_sample_repo/` and
`demo_workspace_library_repo/` on disk with the patched files.

**Important implementation details:** `sample_repo/` and `library_repo/`
(the checked-in originals) are **never modified** by this script — only the
`demo_workspace_*` copies are; re-running `demo.py` is always safe/idempotent
because `_fresh_workspace` deletes and recreates the workspace each time.

**Potential interview questions:** Why not just fix all the other bugs in
the real fixture repos permanently? (Then the answer-key bugs in
`BUGS.md`/`tests` would no longer exist to demo — the disposable-workspace
approach keeps the checked-in fixtures as a stable, reusable answer key.)

**One-line explanation I can say:** "This is the rehearsal-safe demo script —
it isolates one bug at a time in disposable repo copies so the agent's
real, whole-suite test check doesn't get confused by the *other* seeded
bugs sitting nearby."

---

### `tests/test_agent.py`

**Purpose:** verify the agent's own code — guardrails and retriever
behavior — independent of any LLM call.

**Why this file exists:** per the README's "Definition of done," to prove
guardrail rejection, retry-cap enforcement, and retrieval relevance ranking
actually work, without needing a live LLM API call (none of these 8 tests
call `call_llm` or hit a network API).

**Main classes/functions (all are test functions, pytest-discovered):**

| Function | What it tests |
|---|---|
| `test_guardrail_rejects_invalid_syntax` | A syntactically broken patch is rejected and never written |
| `test_guardrail_accepts_valid_syntax_within_repo` | A valid patch inside the repo root is written |
| `test_guardrail_rejects_path_outside_repo` | A path outside `repo_root` is rejected and never written |
| `test_is_path_within_repo` | Direct unit test of the path-whitelist helper |
| `test_retry_cap_is_enforced` | 3 attempts allowed, a 4th is refused |
| `test_retry_cap_never_exceeds_guardrail_max_even_if_caller_asks_for_more` | `max_retries=999` still clamps to 3 |
| `test_wall_clock_timeout_enforced` | An expired wall-clock budget refuses further retries |
| `test_retriever_ranks_by_relevance` | `calculate_average_item_price` appears in real ChromaDB results for a matching bug description, sorted by ascending distance |

**Dependencies:** `agent.retriever`, `agent.guardrails`, pytest's `tmp_path`
fixture.

**Called by:** `python -m pytest tests/ -v`.

**Calls:** `retriever.index_repo`, `retriever.retrieve_context`,
`guardrails.validate_and_write_patch`, `guardrails.is_path_within_repo`,
`guardrails.RunBudget`.

**Input:** none beyond pytest fixtures.

**Output:** pass/fail per test.

**Important implementation details:**
`test_retriever_ranks_by_relevance` is the **only** test here that actually
exercises the real embedding model and a real ChromaDB index (it calls
`retriever.index_repo(SAMPLE_REPO)` for real) — the rest are pure
guardrail/budget unit tests with no ML dependency at all.

**Potential interview questions:** Why no test that exercises `call_llm` or
the full `run_react_loop`? (**Not clearly established from the codebase** —
inferred reasonably: doing so would require a live, metered LLM API call
inside a test suite, which is both slow and would fail without configured
API keys/network access — this project's own test suite avoids that
dependency entirely.)

**One-line explanation I can say:** "This is my own test suite for the
agent's code — guardrails and retrieval — deliberately with zero live LLM
calls."

---

### `sample_repo/` and `library_repo/` (fixture repos)

**Purpose:** two structurally different, self-contained target codebases
with intentionally seeded bugs, used to demo and validate the agent against
real (if small) Python repos rather than against itself.

**Why these exist:** proving the pipeline "generalizes to arbitrary
codebases" requires actually running it against more than one codebase —
`library_repo/` (different domain: book lending, not e-commerce; different
file layout; different bug types: a boolean-logic bug, an `IndexError`, and
integer-division truncation, vs. `sample_repo`'s `ZeroDivisionError`,
off-by-one, wrong comparison, mutable-default, and `KeyError`) is what
actually demonstrates that, per the README's own stated rationale.

**Contents (`sample_repo/`):** `cart.py`, `checkout.py`, `discounts.py`,
`inventory.py` (the buggy modules) + one `test_*.py` per module + `BUGS.md`
(the answer key). 5 seeded bugs, verified directly in the source: a
`# BUG:` comment sits on the exact broken line in every case (confirmed by
reading each file — e.g. `checkout.py` line 10, `cart.py` line 4,
`discounts.py` line 8, `inventory.py` lines 5 and 10), and each matches its
description in `BUGS.md` exactly.

**Contents (`library_repo/`):** `catalog.py`, `members.py`, `lending.py`,
`loan_stats.py` + one `test_*.py` per module (except `catalog.py`, which is
bug-free — confirmed no `# BUG:` comment in it) + `BUGS.md`. 3 seeded bugs,
same verification: `members.py` line 5 (`or` vs `and`), `lending.py` line 17
(`loan_log[-1]` with no empty-check), `loan_stats.py` line 6 (`//` instead of
`/`).

**Called by:** `demo.py` (via disposable workspace copies),
`tests/test_agent.py` (`SAMPLE_REPO` constant), and directly via
`python -m pytest sample_repo/ -v` / `library_repo/ -v` or the
`/resolve-issue` API.

**Important implementation details — verified, not assumed:** every
documentation claim checked against these fixtures' actual `# BUG:` comments
matched their `BUGS.md` description exactly; **no discrepancy found** between
documentation and code for either fixture.

**One-line explanation I can say:** "Two structurally different fixture
repos with answer-key bugs — the second one exists specifically to prove the
pipeline isn't hardcoded to the first one's shape."

---

### Configuration and dependency files

**`requirements.txt`:** eight unpinned package names — `fastapi`, `uvicorn`,
`chromadb`, `sentence-transformers`, `google-genai`, `groq`, `pytest`,
`python-dotenv`. **Worth noting explicitly**: no version pins (no `==x.y.z`)
appear in `requirements.txt` itself — `LIBRARIES.md`'s version table
documents what happened to be installed at the time it was written, but that
document is *not* the same as a pinned requirements file, and a fresh
`pip install -r requirements.txt` today could resolve to different (newer)
versions than what `LIBRARIES.md` records. This is a real, verifiable
characteristic of the repo, not an assumption (see Part 16).

**`.env.example`:** documents the exact two expected environment variable
names, `GeminiAPI` and `GroqAPI`, with placeholder values and links to get
free-tier keys — matches `agent/planner_agent.py`'s `os.getenv("GeminiAPI")`/
`os.getenv("GroqAPI")` exactly (no discrepancy).

**`reports/` directory:** created at runtime by `os.makedirs(REPORTS_DIR,
exist_ok=True)` in `resolve_issue()`; contains one `{run_id}.json` per run.
At the time of writing this document, it contains one real saved report,
`ed5b487d1cac.json`, used throughout this document as authentic example
output (see Part 3, Part 12).

**`chroma_store/` directory:** ChromaDB's persistent on-disk data — created
by `os.makedirs(CHROMA_PERSIST_DIR, exist_ok=True)` in `get_client()`; at
the time of writing contains numerous UUID-named subfolders (one per
collection version ever created across every `index_repo()` call made in
this environment's history), each holding the raw HNSW index binary files
(`data_level0.bin`, `header.bin`, `length.bin`, `link_lists.bin`) — see Part 6.

**`README.md` / `ARCHITECTURE.md` / `DEMO.md` / `LIBRARIES.md`:** four
separate, already very thorough project documents — `README.md` (overview +
setup + run instructions), `ARCHITECTURE.md` (deep-dive companion, module by
module, including a full guardrails security breakdown that this document's
Part 9 draws on directly), `DEMO.md` (live-demo script and talking points),
`LIBRARIES.md` (license-verified dependency notes). This `PROJECT_MASTERY.md`
document cross-checked every factual claim in these four files against the
actual source code while being written — no discrepancy between the
documentation and the implementation was found anywhere in this codebase.

---

# PART 11 — FUNCTION-BY-FUNCTION IMPORTANT CODE

These are the functions worth being able to explain line-by-line in a
presentation or interview — the rest of the codebase is either thin
delegation or straightforward.

## `extract_chunks(file_path) -> List[Dict[str, Any]]` (retriever.py)

```python
def extract_chunks(file_path: str) -> List[Dict[str, Any]]:
    with open(file_path, "r", encoding="utf-8") as f:
        source = f.read()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines()
    chunks = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = node.lineno - 1
            end = getattr(node, "end_lineno", node.lineno)
            code = "\n".join(lines[start:end])
            chunks.append({...})
    return chunks
```

**Purpose:** parse one file, return one chunk per function/class.

**Step-by-step:** read the file → parse it into an AST (bail to `[]` on
`SyntaxError`) → split source into a line list → walk every node in the
tree → for each function/class node, slice its exact line range out of the
line list and record it with metadata.

**Important variables:** `start`/`end` are 0-indexed/1-indexed line
boundaries respectively (deliberately asymmetric — `lineno - 1` converts to
0-indexed for list slicing, while `end_lineno` is used as-is because Python
slicing's upper bound is exclusive, which happens to align with a 1-indexed
inclusive end line).

**Inputs:** a filesystem path to a `.py` file.

**Outputs:** a list of dicts (empty if the file fails to parse).

**Exceptions/failures:** only `SyntaxError` is handled (silently, returning
`[]`); an `OSError` (file not found, permission denied) is **not** caught
here and would propagate up.

**Who calls it:** `index_repo()`, once per `.py` file found under the
target repo.

**What it calls:** stdlib `ast.parse`, `ast.walk`.

**Why implemented this way:** using the AST's own `lineno`/`end_lineno`
instead of regex/indentation-guessing gives exact, grammar-correct chunk
boundaries — see Part 5.

---

## `index_repo(repo_path) -> int` (retriever.py)

**Purpose:** fully rebuild the vector index for a repo.

**Step-by-step:** get the ChromaDB client → delete the existing
`"repo_chunks"` collection (swallowing the exception if it didn't exist) →
create a fresh collection → walk every `.py` file under `repo_path` via
`Path(repo_path).rglob("*.py")` → call `extract_chunks` on each, collecting
all chunks → if there are none, return `0` early → get the embedder → batch-
embed every chunk's code in one `encode()` call → build parallel `ids` and
`metadatas` lists → one `collection.add(...)` call → return the chunk count.

**Important variables:** `all_chunks` (flat list across every file);
`documents`/`embeddings`/`ids`/`metadatas` are four parallel lists, same
order, same length — required by ChromaDB's `add()` signature.

**Inputs:** `repo_path: str`.

**Outputs:** `int` (chunks indexed).

**Exceptions/failures:** `client.delete_collection` failures are swallowed
(`except Exception: pass`) — this is intentionally broad since the only
expected failure is "collection doesn't exist yet," which isn't a real
error.

**Who calls it:** `agent/loop.py::resolve_issue` (every run),
`main.py::index_repo_endpoint`, `tests/test_agent.py`,
`agent/tools.py`'s and `agent/planner_agent.py`'s own `__main__` demo blocks.

**What it calls:** `get_client`, `extract_chunks`, `get_embedder`,
`embedder.encode`, `collection.add`.

**Why implemented this way:** a full rebuild (rather than incremental
diffing) is the simplest correct way to guarantee the index never contains
stale chunks from a prior repo state — a deliberate simplicity tradeoff (see
Part 16 for its cost on large repos).

---

## `retrieve_context(bug_description, top_k=3) -> List[Dict[str, Any]]` (retriever.py)

**Purpose:** find the top-k chunks most relevant to a bug description.

**Step-by-step:** get the ChromaDB client → try to fetch the
`"repo_chunks"` collection, returning `[]` immediately if it doesn't exist
yet (no repo has been indexed) → embed the single query string → call
`collection.query(...)` → unpack the (nested list) results → zip
documents/metadata/distances together into one flat list of result dicts.

**Important variables:** `results.get("documents", [[]])[0]` — the `[0]`
indexes into the outer per-query-embedding list, since ChromaDB's `query()`
supports batched queries but this project only ever sends one query
embedding at a time.

**Inputs:** `bug_description: str`, `top_k: int`.

**Outputs:** a list of `{"code", "file_path", "symbol_name", "symbol_type",
"distance"}` dicts, ordered by relevance (closest first).

**Exceptions/failures:** a missing collection is handled gracefully
(`except Exception: return []`) — this is deliberately broad, catching
whatever exception type ChromaDB raises for "collection not found" without
needing to know its exact type.

**Who calls it:** `agent/tools.py::retrieve_context` (wrapper), which is
called by `run_react_loop` as the very first action of every run.

**What it calls:** `get_client`, `get_embedder`, `embedder.encode`,
`collection.query`.

**Why implemented this way:** returning `[]` on a missing collection (rather
than raising) lets a caller handle "nothing indexed yet" as an empty-result
case rather than a crash.

---

## `is_path_within_repo(path, repo_root) -> bool` (guardrails.py)

```python
def is_path_within_repo(path: str, repo_root: str) -> bool:
    repo_root_abs = os.path.abspath(repo_root)
    target_abs = os.path.abspath(path)
    try:
        common = os.path.commonpath([repo_root_abs, target_abs])
    except ValueError:
        return False
    return common == repo_root_abs
```

**Purpose:** the path-whitelist guardrail check.

**Step-by-step:** resolve both paths to absolute form → compute their
longest common path prefix → the target is "inside" the repo root **only
if** that common prefix is *exactly* the repo root itself (not some
ancestor of it, and not a same-named sibling directory).

**Important variables:** `common` — if `target_abs` were, say,
`.../sample_repo_evil/x.py` and `repo_root_abs` were `.../sample_repo`, their
`commonpath` would be `.../` (the parent), not `.../sample_repo` — correctly
rejecting the near-miss sibling-directory case, not just literal `../`
traversal.

**Inputs:** two path strings.

**Outputs:** `bool`.

**Exceptions/failures:** `ValueError` from `commonpath` (paths that share no
common root at all, e.g. different Windows drive letters) is caught and
treated as **not** within the repo — fail-closed.

**Who calls it:** `validate_and_write_patch` (every guardrailed write),
`tests/test_agent.py` directly.

**What it calls:** stdlib `os.path.abspath`, `os.path.commonpath`.

**Why implemented this way:** `commonpath`-based comparison is robust to
`..`-style traversal, symlink-free relative-path tricks, and the sibling-
directory near-miss case, without needing custom string parsing of `..`
segments.

---

## `validate_and_write_patch(path, new_code, repo_root) -> Tuple[bool, str]` (guardrails.py)

**Purpose:** the single gate every LLM-authored patch must pass before
touching disk.

**Step-by-step:** check the path is within the repo (reject with a message
if not) → check the code parses as valid Python via `validate_syntax`
(reject with a message if not) → **only then** open the file for writing and
write the new content → return success.

**Important variables:** the two checks are ordered path-first,
syntax-second — a path outside the repo is rejected before syntax is even
checked, so a hostile path can't be used to probe whether particular code
would parse.

**Inputs:** `path`, `new_code`, `repo_root`.

**Outputs:** `(bool, str)` — success flag and a human-readable message,
either an error explanation or a success confirmation.

**Exceptions/failures:** any `OSError` from the actual `open(path, "w")`
call (e.g. a permissions error, disk full) is **not** caught here — it would
propagate up uncaught, unlike the two validation failures above, which are
handled as normal `(False, message)` returns rather than exceptions.

**Who calls it:** `agent/tools.py::write_patch` (its only caller in
production code), `tests/test_agent.py` directly.

**What it calls:** `is_path_within_repo`, `validate_syntax`, `open`.

**Why implemented this way:** returning `(False, message)` instead of
raising for the two *expected*, common failure modes (bad path, bad syntax)
lets `run_react_loop` treat a guardrail rejection as ordinary retry-worthy
feedback (feeding the rejection message back to the LLM as `last_failure`),
rather than an exceptional program error.

---

## `RunBudget` (guardrails.py)

**Purpose:** the run's retry-count and wall-clock-time enforcement object.

**Step-by-step (`__init__`):** clamp the requested `max_retries` to the
hard `MAX_RETRIES` ceiling → store `timeout_seconds` as given (**not**
clamped to any hard ceiling, unlike `max_retries`) → initialize
`attempts = 0` → record the start time via `time.monotonic()` (a
monotonic clock, immune to system clock adjustments, appropriate for
measuring elapsed duration).

**`can_retry()`:** returns `False` if either the attempt count has reached
`max_retries`, **or** if elapsed wall-clock time has reached
`timeout_seconds` — whichever limit is hit first ends the run.

**`record_attempt()`:** increments the internal counter; called once per
loop iteration, right before that attempt's work begins.

**`time_remaining()`:** returns the remaining timeout budget, clamped to
never go negative (`max(0.0, ...)`) — **not currently called anywhere in
production code** (verified: no call site for `time_remaining()` exists
outside its own `__main__` demo block) — it's an unused-but-available
utility method.

**Inputs:** `max_retries`, `timeout_seconds` (constructor).

**Outputs:** `bool` (`can_retry`), `float` (`time_remaining`).

**Who calls it:** `agent/loop.py::resolve_issue` (constructs it),
`agent/planner_agent.py::run_react_loop` (calls `can_retry()`/
`record_attempt()` every iteration), `tests/test_agent.py`.

**Why implemented this way:** clamping only `max_retries` (not
`timeout_seconds`) to a hard ceiling means a caller *can* still request an
arbitrarily long wall-clock timeout — the codebase treats "too many
attempts" as the security/cost-relevant limit needing a hard, un-overridable
cap, while treating the *duration* budget as caller-configurable. **This
asymmetry is a real, verifiable property of the code** — worth being ready
to explain if asked why only one of the two limits is hard-clamped.

---

## `call_llm(prompt) -> Dict[str, str]` (planner_agent.py)

**Purpose:** the provider/model fallback chain (see Part 8).

**Step-by-step:** get (or lazily build) the Gemini client; if it exists,
try each model in `GEMINI_MODELS` in order, returning immediately on the
first success, collecting an error string on each failure → get (or lazily
build) the Groq client; if it exists, try the one Groq model, returning on
success or collecting an error → if nothing succeeded: raise a specific "not
configured" error if there were literally zero attempts (both clients were
`None`), otherwise raise a combined error listing every individual failure.

**Important variables:** `errors: List[str]` — accumulates a human-readable
trail of every failed attempt across both providers, joined into the final
`RuntimeError`'s message if everything fails — this is what makes a total
failure's error message actually diagnostic (which provider/model failed
and why) rather than a generic "LLM call failed."

**Inputs:** `prompt: str`.

**Outputs:** `{"text": str, "provider": str, "model": str}`.

**Exceptions/failures:** `RuntimeError`, only if every single
provider/model attempt failed (or none were configured).

**Who calls it:** `run_react_loop`, once per attempt.

**What it calls:** `_get_gemini_client`, `_get_groq_client`, the Gemini/Groq
SDKs' `generate_content`/`chat.completions.create` methods.

**Why implemented this way:** returning immediately on the first success
(rather than always trying every option) minimizes latency/cost — it's a
fallback chain, not a "try everything and compare" strategy.

---

## `parse_structured_response(text) -> Dict[str, str]` (planner_agent.py)

**Purpose:** extract `plan`/`file_path`/`code` from the LLM's raw text
response.

**Step-by-step:** strip literal `**` markdown-bold markers from the whole
text → run three separate regexes (`PLAN:\s*(.*?)\s*FILE:`,
`FILE:\s*(.*?)\s*CODE:`, `CODE:\s*(.*?)\s*(END_CODE|$)`), each with
`re.DOTALL` so `.` matches newlines too → if any of the three fails to
match, raise `PatchParseError` with the full raw text included for
debuggability → strip whitespace and backticks from the file path → strip a
leading/trailing markdown code fence from the code block if present → raise
`PatchParseError` again if any of the three final strings is empty after
stripping.

**Important variables:** the three regexes are **non-greedy**
(`.*?`) and anchored to the *next* delimiter word, which is what lets them
correctly extract exactly the `PLAN` section without swallowing the `FILE`/
`CODE` sections that follow it.

**Inputs:** `text: str` (raw LLM output).

**Outputs:** `{"plan": str, "file_path": str, "code": str}`.

**Exceptions/failures:** `PatchParseError` on any missing/empty section —
this is a custom exception (defined right above this function), not a
built-in one, so callers can catch it specifically without also catching
unrelated `ValueError`s etc.

**Who calls it:** `run_react_loop`, once per attempt, immediately after
`call_llm` returns.

**What it calls:** stdlib `re.search`, `re.sub`.

**Why implemented this way:** regex-based structured parsing is simple and
fully sufficient given the prompt explicitly dictates the exact expected
format — a heavier approach (e.g. asking the model for JSON, or using a
proper grammar parser) would be more robust to format drift but adds
complexity this project's scope doesn't need.

---

## `run_react_loop(repo_path, bug_description, budget) -> Dict[str, Any]` (planner_agent.py)

Already traced in full, step-by-step, in Part 7's "The exact ReAct loop"
section above — see there for the complete 10-step breakdown. Key point
worth repeating here: retrieval and full-file reading happen **once**,
outside the retry loop; only the LLM call → parse → write → test cycle
repeats per attempt.

---

## `resolve_issue(repo_path, bug_description, max_retries=2) -> Dict[str, Any]` (loop.py)

**Purpose:** the single top-level function every entry point calls.

**Step-by-step:** generate a random `run_id` → record the start time →
ensure `reports/` exists → re-index the target repo → construct a
`RunBudget` (clamped `max_retries`, the module-level
`WALL_CLOCK_TIMEOUT_SECONDS`) → run `run_react_loop` → assemble a report
dict combining the run metadata with the loop's result → write it to
`reports/{run_id}.json` as pretty-printed JSON → attach the file path to the
returned dict.

**Important variables:** `report` is built by merging fixed run metadata
(`run_id`, `repo_path`, `bug_description`, `elapsed_seconds`) with the
loop's own result dict's fields (`status`, `attempts`, `final_patch`,
`history`) — a deliberate flattening into one dict rather than nesting the
loop's result under a sub-key.

**Inputs:** `repo_path`, `bug_description`, `max_retries` (default `2` —
note this differs from `RunBudget`'s own internal default of `3`; the API
layer's default is intentionally more conservative than the hard ceiling).

**Outputs:** the full report dict (also persisted to disk).

**Exceptions/failures:** no try/except anywhere in this function — an
exception from `index_repo`, `run_react_loop`, or the file write would
propagate all the way up to the caller (e.g. surfacing as an unhandled
`500` error if called from `main.py`, since `main.py` has no exception
handler around this call either).

**Who calls it:** `main.py::resolve_issue_endpoint`, `demo.py`, the CLI
(`python -m agent.loop`).

**What it calls:** `retriever.index_repo`, `RunBudget`, `run_react_loop`,
`json.dump`.

**Why implemented this way:** centralizing run-ID generation, timing, and
report serialization here (rather than in `planner_agent.py`) means any
future caller of `run_react_loop` that doesn't want a report file has a
clean seam to bypass this layer — stated directly as this module's design
rationale in `ARCHITECTURE.md`.

---

## FastAPI endpoints (`main.py`)

**`resolve_issue_endpoint(req: ResolveIssueRequest)`:**
**Step-by-step:** validate `req.repo_path` is a real directory (else
`HTTPException(400)`) → call `resolve_issue(req.repo_path,
req.bug_description, max_retries=req.max_retries)` → return its result
directly as the JSON response body (FastAPI serializes the returned dict
automatically).

**Why implemented this way:** no business logic at all beyond the
directory-existence check — everything else is delegated, keeping the HTTP
layer a thin, optional shell around an already-complete, independently
runnable pipeline (verified directly: `python -m agent.loop` performs the
identical operation with no FastAPI involved at all).

---

# PART 12 — COMPLETE END-TO-END EXECUTION TRACE

This trace uses **real, saved output from this codebase** —
`reports/ed5b487d1cac.json` — rather than a hypothetical run, for
**Bug 1 from `sample_repo/BUGS.md`**:
> "Checking out with an empty cart crashes with a ZeroDivisionError instead
> of returning a zero total."

**IMPORTANT honesty note up front**: this specific saved report's final
`status` is `"failed"` — not because the ZeroDivisionError fix itself was
wrong, but because `sample_repo/` (run directly, not through `demo.py`'s
bug-isolation) still had its other 4 independent seeded bugs present, so
`run_tests()`'s whole-suite check correctly reported unrelated failures.
This is a genuinely useful trace precisely *because* it's real, unedited
output that demonstrates the exact nuance `README.md`/`DEMO.md` both warn
about (see Part 24) — not a cherry-picked "everything worked perfectly"
example.

1. **User sends API request** — conceptually, `POST /resolve-issue` with
   `{"repo_path": "sample_repo", "bug_description": "Checking out with an
   empty cart crashes with a ZeroDivisionError instead of returning a zero
   total.", "max_retries": 2}` (this exact report could equally have come
   from `python -m agent.loop`, which produces an identical report shape —
   the saved file doesn't itself record which entry point was used).

2. **FastAPI receives request** — `main.py::resolve_issue_endpoint(req)`.

3. **Pydantic validates it** — `ResolveIssueRequest` confirms `repo_path`
   and `bug_description` are strings and `max_retries` is an int (defaulting
   to `2` if omitted).

4. **`resolve_issue()` starts** — `agent/loop.py`: generates `run_id =
   "ed5b487d1cac"`, records `start_time`, ensures `reports/` exists.

5. **Repository indexing** — `retriever.index_repo("sample_repo")`: drops
   and recreates the `"repo_chunks"` ChromaDB collection.

6. **Python files discovered** — `Path("sample_repo").rglob("*.py")` finds
   `cart.py`, `checkout.py`, `discounts.py`, `inventory.py`,
   `test_cart.py`, `test_checkout.py`, `test_discounts.py`,
   `test_inventory.py`.

7. **AST parses files** — `extract_chunks()` runs `ast.parse` on each.

8. **Chunks created** — one dict per top-level function (e.g.
   `calculate_average_item_price`, `checkout`, `add_item`, `cart_total`,
   `get_discount_rate`, `has_sufficient_stock`, `get_stock_level`, plus every
   `test_*` function in the four test files).

9. **Embeddings generated** — `embedder.encode(documents)` (the
   `all-MiniLM-L6-v2` model, loaded once via the `get_embedder()` singleton)
   turns every chunk's source text into a 384-dim vector, in one batched
   call.

10. **ChromaDB stores them** — one `collection.add(documents=...,
    embeddings=..., ids=..., metadatas=...)` call.

11. **Bug description embedded** — `run_react_loop` calls
    `TOOLS["retrieve_context"](bug_description, 3)` →
    `embedder.encode([bug_description])`.

12. **Vector search** — `collection.query(query_embeddings=..., n_results=3)`.

13. **Top-k chunks returned** — per the real saved report's `history`, the
    actual top-3 hits were: `test_checkout_empty_cart_does_not_crash`,
    `calculate_average_item_price`, `checkout`.

14. **Relevant full files read** — `TOOLS["read_file"]` reads the complete,
    current contents of `test_checkout.py` and `checkout.py` (the two unique
    `file_path`s among those 3 chunks).

15. **Prompt constructed** — `build_prompt(bug_description, context,
    file_contents, last_failure=None)` on attempt 1 (no failure block yet).

16. **Gemini called** — `call_llm(prompt)` → `gemini-3-flash-preview`
    succeeds on the first try (confirmed by the report's
    `"provider": "gemini", "model": "gemini-3-flash-preview"`).

17. **Response returned** — Gemini's raw text, containing a `PLAN:`/
    `FILE:`/`CODE:` block.

18. **PLAN/FILE/CODE parsed** — `parse_structured_response` extracts:
    `plan = "Modify calculate_average_item_price to return 0.0 when the
    cart is empty to avoid a ZeroDivisionError."`, `file_path =
    ".../sample_repo/checkout.py"`, and the corrected full file content.

19. **Guardrails execute** — `validate_and_write_patch`: path check passes
    (inside `sample_repo`), syntax check passes (`ast.parse` succeeds on the
    corrected file) — so far, no discrepancy from a "clean success" trace.

20. **Patch written** — `checkout.py` is overwritten with the corrected
    source (confirmed: `"detail": "Patch written to ...checkout.py"`).

21. **pytest runs** — `run_tests("sample_repo")` — `subprocess.run([sys.executable,
    "-m", "pytest", "sample_repo", "-v"], ...)`.

22. **Result returned** — attempt 1's captured test output in the real
    report is an unusual, noisy traceback ending in `KeyboardInterrupt`
    during pytest's own module import chain — **this is not a normal
    assertion-failure result, and its exact cause is not established by the
    code**; it reads as an environment-level hiccup in that specific
    subprocess invocation (e.g. an interrupted process on that machine),
    not a designed behavior of `run_tests()`. `result.returncode == 0` was
    evidently `False` regardless, so this counted as a failed attempt.

23. **If failure, failure trace becomes new context** — `last_failure` is
    set to that raw output; attempt 2's prompt includes it via
    `build_prompt`'s `failure_block`.

24. **Retry** — attempt 2: Gemini (`gemini-3-flash-preview` again) returns a
    refined plan (*"Update calculate_average_item_price to check if the
    cart is empty and return 0.0 to prevent a ZeroDivisionError."*), the
    patch is written again (guardrails pass again), and `run_tests` runs
    again. This time the output is a **clean, real** pytest summary: `4
    failed, 6 passed` — and critically, the 4 failures are
    `test_add_item_seen_list_not_shared_across_carts` (Bug 4, mutable
    default — a *different*, still-seeded bug), `test_get_discount_rate_top_tier`
    (Bug 2, off-by-one — different bug),
    `test_get_stock_level_missing_product_returns_zero` (Bug 5, KeyError —
    different bug), and `test_has_sufficient_stock_exact_match` (Bug 3,
    wrong comparison — different bug). **None of these are the
    ZeroDivisionError bug this run was actually targeting** —
    `test_checkout_empty_cart_does_not_crash` is not in the failure list,
    meaning the actual bug being fixed was very likely genuinely resolved by
    this point.

25. **Final report generated** — since `max_retries=2` and both attempts
    are now consumed, `budget.can_retry()` is `False`; the loop exits with
    `final_status = "failed"` (it never reaches the `passed` branch, because
    the *whole suite* — including the 4 unrelated pre-existing bugs — never
    returns a clean pass). `resolve_issue` assembles the report:
    `{"run_id": "ed5b487d1cac", "status": "failed", "attempts": 2,
    "final_patch": null, ...}` and writes it to
    `reports/ed5b487d1cac.json`.

26. **API response returned** — the exact same dict would be returned as
    the `POST /resolve-issue` HTTP response body if this run had come
    through the API.

**The teaching point of this specific real trace**: `status: "failed"` here
does **not** mean the agent failed to understand or fix the described bug —
the evidence (attempt 2's failure list not containing the checkout test)
strongly suggests it fixed it correctly on the very first real attempt. It
means `run_tests()` correctly caught that 4 *other*, unrelated, still-seeded
bugs were present in the same repo — exactly the whole-suite regression-
check nuance `README.md`'s "Note on running this against the whole repo"
section and `DEMO.md` both explicitly warn about. `demo.py` exists
specifically to avoid this confusing effect during a live demo by isolating
one bug at a time (see Part 10's `demo.py` writeup).

---

# PART 13 — DATA FLOW

## 1. Repository indexing

```
repo_path
  │
  ▼
Path(repo_path).rglob("*.py")  ──►  [file1.py, file2.py, ...]
  │
  ▼ (per file)
ast.parse(source) ──► AST ──► ast.walk() ──► FunctionDef/AsyncFunctionDef/ClassDef nodes
  │
  ▼
extract_chunks() ──► [{file_path, symbol_name, symbol_type, code, start_line, end_line}, ...]
  │
  ▼ (all chunks, batched)
embedder.encode(documents) ──► [[384 floats], [384 floats], ...]
  │
  ▼
collection.add(documents, embeddings, ids, metadatas)  ──►  chroma_store/ (on disk)
```

## 2. RAG retrieval

```
bug_description (string)
  │
  ▼
embedder.encode([bug_description]) ──► [384 floats]
  │
  ▼
collection.query(query_embeddings=[...], n_results=top_k)
  │
  ▼
{documents: [[...]], metadatas: [[...]], distances: [[...]]}
  │
  ▼ (zipped + reshaped)
[{code, file_path, symbol_name, symbol_type, distance}, ...]   (sorted by distance, ascending)
```

## 3. LLM patch generation

```
context (top-k chunks) ──► unique file_paths ──► read_file() each ──► file_contents dict
  │
  ▼
build_prompt(bug_description, context, file_contents, last_failure)
  │
  ▼
call_llm(prompt)
  │  tries: gemini-3-flash-preview → gemini-3.1-flash-lite → groq/llama-3.3-70b-versatile
  ▼
raw LLM text  ──►  parse_structured_response()  ──►  {plan, file_path, code}
```

## 4. ReAct loop

```
        ┌─────────────────────────────────────────────────────────┐
        │  while budget.can_retry():                               │
        │                                                           │
        │   THOUGHT  "attempt N" (+ "feeding back previous failure")│
        │      │                                                    │
        │      ▼                                                    │
        │   ACTION   call_llm(prompt)  ──►  parse response           │
        │      │            │ parse error? ──► last_failure, retry  │
        │      ▼                                                    │
        │   ACTION   write_patch(file, code, repo_root)              │
        │      │            │ guardrail rejected? ──► last_failure, retry │
        │      ▼                                                    │
        │   ACTION   run_tests(repo_path)                            │
        │      │                                                    │
        │      ▼                                                    │
        │   OBSERVATION  passed? ──► break, status=success            │
        │                failed? ──► last_failure = test_output, loop │
        └─────────────────────────────────────────────────────────┘
             bounded by: attempts >= max_retries (clamped to 3)  OR
                         elapsed wall-clock time >= timeout_seconds
```

## 5. Guardrail flow

```
(path, new_code, repo_root)
  │
  ▼
is_path_within_repo(path, repo_root)?
  │  NO ──► reject: "outside the whitelisted repo root"  (never written)
  ▼ YES
validate_syntax(new_code)  [ast.parse]
  │  NO ──► reject: "invalid Python syntax — <parser error>"  (never written)
  ▼ YES
open(path, "w").write(new_code)
  │
  ▼
(True, "Patch written to <path>")
```

## 6. Complete system

```
 Caller (HTTP client / Swagger UI / CLI)
   │
   ▼
 main.py (FastAPI)  ──delegates──►  agent/loop.py :: resolve_issue()
                                          │
                     ┌────────────────────┼─────────────────────────┐
                     ▼                    ▼                         ▼
          agent/retriever.py     agent/planner_agent.py       reports/{run_id}.json
          index_repo()           run_react_loop()              (written at the end)
          retrieve_context()          │
                                       ├──► agent/tools.py (TOOLS dict: 4 named tools)
                                       │        │
                                       │        └──► agent/guardrails.py (path + syntax + budget)
                                       │
                                       └──► Gemini / Groq SDKs (network calls)
```

---

# PART 14 — WHY EACH TECHNOLOGY WAS CHOSEN

For each: what it is / problem it solves / why this project uses it /
alternative / why current approach is reasonable / limitations. Reasoning
not directly stated in project docs is explicitly labeled **[inference]**.

### Python
**What/problem:** a general-purpose, widely-used language with excellent
ML/data and web-framework ecosystems. **Why used:** the whole stack —
FastAPI, ChromaDB's Python client, sentence-transformers, the Gemini/Groq
SDKs — is Python-native; the target fixture repos are Python, and `ast` is a
stdlib module only available for Python source itself. **Alternative:**
Node.js/TypeScript, Go. **Why reasonable:** the AST-based chunking guardrail
specifically depends on Python's own `ast` module, which only parses Python
— **[inference]**: this is very likely *why* the whole project (and its
fixtures) is Python-only, not an incidental choice. **Limitations:** the
whole pipeline is inherently Python-source-only (see Part 16).

### FastAPI
**What/problem:** solves manual request parsing/validation/API-doc
boilerplate for Python web APIs. **Why used:** to expose the pipeline over
HTTP with type-safe request models and free interactive docs (`README.md`'s
own stated goal: "exposed as a REST API via FastAPI"). **Alternative:**
Flask, Django REST Framework. **Why reasonable:** FastAPI's automatic
Swagger UI is directly used throughout `DEMO.md`'s live-demo script — a
real, exploited benefit, not just a nice-to-have. **Limitations:** none
specific to this project's scope surfaced in the code (e.g. no auth,
no async endpoint usage — both irrelevant at this project's scale).

### Uvicorn
**What/problem:** something has to actually accept HTTP connections and
serve the FastAPI app. **Why used:** FastAPI's own recommended/standard ASGI
server. **Alternative:** Hypercorn, Daphne. **Why reasonable:** standard,
zero-config choice for local development (`--reload` flag used throughout
docs). **Limitations:** none surfacing at this project's scale (single local
dev server, not a production deployment).

### Pydantic
**What/problem:** declarative request validation instead of manual
`if`-checks. **Why used:** it's what FastAPI is built on — `IndexRepoRequest`/
`ResolveIssueRequest` are `BaseModel` subclasses. **Alternative:** manual
dict validation, `marshmallow`. **Why reasonable:** comes "for free" with
FastAPI; no extra integration cost. **Limitations:** none surfaced — request
shapes here are simple (2-3 flat fields).

### sentence-transformers
**What/problem:** turning text into embeddings without hand-rolling
tokenization/model-inference code. **Why used:** to produce the local
embeddings this project's RAG pipeline needs, entirely offline after the
first download — matching the stated "100% local/free" goal in
`README.md`. **Alternative:** OpenAI/Gemini/Cohere hosted embedding APIs.
**Why reasonable:** avoids a network call and a cost per embedding, at the
cost of running a (smaller, less powerful) local model instead of a
larger hosted one. **Limitations:** local CPU inference is slower than a
hosted API's dedicated hardware for very large repos (see Part 16).

### `all-MiniLM-L6-v2`
**What/problem:** which specific embedding model to load. **Why used:** a
small, fast, well-regarded general-purpose sentence-embedding model — small
enough to run on CPU with no GPU requirement (**[inference]**: this is a
very plausible reason for the choice, in keeping with the project's stated
"100% local/free, no Docker" goal, though the code/docs never state this
explicitly as the reason for choosing *this specific* model over another
sentence-transformers model). **Alternative:** a larger sentence-transformers
model (e.g. `all-mpnet-base-v2`, more accurate but slower/larger), or a
code-specific embedding model. **Why reasonable:** good enough accuracy for
this project's small fixture repos, at low latency/resource cost.
**Limitations:** it's a general-purpose *sentence* embedding model, not a
model specifically trained to embed *code* — see Part 16.

### ChromaDB
**What/problem:** needs a vector similarity search without standing up a
database server. **Why used:** embeddable, local, `PersistentClient`
requires zero infrastructure — matches "100% local/free... no Docker."
**Alternative:** Pinecone, Weaviate, Qdrant, FAISS (a raw library rather
than a database), pgvector. **Why reasonable:** no server to run/pay for,
directly embeddable in a Python process, sufficient for the scale of a demo
project. **Limitations:** single shared collection design (see Part 6/16),
no explicitly configured distance metric.

### Gemini
**What/problem:** need a capable LLM to write code patches. **Why used:**
primary provider — has a usable free tier (`README.md`: "free-tier LLM
APIs (Gemini primary, Groq fallback)"). **Alternative:** OpenAI GPT models,
Anthropic Claude, a locally-hosted open-weight model. **Why reasonable:**
free tier keeps the whole pipeline usable at zero cost; two specific models
are tried in sequence for extra resilience against one model's quota/
availability. **Limitations:** free-tier daily quotas, model availability
can change over time (see Part 16, and the model-name caveat in Part 8).

### Groq
**What/problem:** need a fallback if Gemini is unavailable/exhausted.
**Why used:** also has a free tier, and is a *different* provider/infra
than Gemini, so the two failure modes (Gemini's specific quota/outage) are
mostly independent. **Alternative:** any other LLM API. **Why reasonable:**
keeps the whole pipeline usable without paying for either provider.
**Limitations:** still a third-party dependency — if *both* providers are
down/exhausted simultaneously, the whole run fails (`RuntimeError`, Part 8).

### AST (`ast` stdlib module)
Covered in depth in Part 5 and Part 14's Python entry — used for both
chunking (`retriever.py`) and patch-syntax validation (`guardrails.py`).
**Why not skip it and use something simpler:** regex/line-based approaches
can't reliably find real function/class boundaries in arbitrary Python code
(Part 5); `ast.parse` is also the simplest possible "is this valid Python"
check, already built into the standard library with no extra dependency.

### Pytest
**What/problem:** need to actually run and interpret a target repo's test
results. **Why used:** the de facto standard Python test runner, used both
as this project's own test framework and as the ground-truth check the
agent runs against the target repo. **Alternative:** `unittest` (stdlib),
`nose2`. **Why reasonable:** virtually every modern Python repo already uses
pytest or is pytest-compatible (since pytest can also discover plain
`unittest`-style tests) — makes the agent broadly applicable to real repos.
**Limitations:** the agent assumes a pytest-discoverable test suite already
exists in the target repo (see Part 16).

### python-dotenv
**What/problem:** loading secrets from a `.env` file into environment
variables without hardcoding them. **Why used:** to keep `GeminiAPI`/
`GroqAPI` out of source control while still being simple `os.getenv()` reads
in code. **Alternative:** a secrets manager, a config file parsed manually,
OS-level environment variables set outside the project. **Why reasonable:**
minimal, standard, zero-infrastructure approach appropriate for a local/demo
project. **Limitations:** not intended for production secret management
(e.g. no rotation, no encryption at rest) — appropriate for this project's
scope, not a critique of it.

---

# PART 15 — DESIGN DECISIONS

### AST chunking
**Problem:** how to split source files into retrievable units.
**Chosen approach:** one chunk per `ast.FunctionDef`/`AsyncFunctionDef`/
`ClassDef` node. **Why:** guarantees complete, coherent, self-contained
chunks (Part 5). **Tradeoff:** nested functions/methods produce overlapping
chunks (Part 5's limitations); no chunk size ceiling for very large
functions. **Alternative:** fixed-line-count splitting, or a more granular
per-statement/per-method chunker.

### Local embeddings
**Problem:** how to embed code/text for retrieval without ongoing cost or a
network dependency. **Chosen approach:** `sentence-transformers` +
`all-MiniLM-L6-v2`, run locally. **Why:** zero marginal cost, works offline
after first download, matches the "100% local/free" goal. **Tradeoff:**
lower embedding quality than a larger hosted model; CPU inference time scales
with repo size. **Alternative:** a hosted embeddings API (OpenAI, Gemini,
Cohere).

### ChromaDB
**Problem:** need efficient nearest-neighbor vector search. **Chosen
approach:** embedded `PersistentClient`, zero server setup. **Why:**
frictionless local development, matches "no Docker" goal. **Tradeoff:** not
designed for high concurrency/multi-tenant production use; single shared
collection in this project's usage means only one repo's index exists at a
time. **Alternative:** a hosted/managed vector DB (Pinecone, Weaviate), or a
raw ANN library (FAISS) with hand-rolled persistence.

### RAG
**Problem:** how to ground the LLM's patch in the actual current repo
instead of hallucinated/remembered code. **Chosen approach:** embed +
retrieve top-k relevant chunks, feed into the prompt. **Why:** the LLM has
never seen this specific repo (Part 3 §2). **Tradeoff:** retrieval quality
directly bounds patch quality — a missed retrieval means a missed fix (Part
16). **Alternative:** fine-tuning (rejected — see Part 21), or sending the
entire repo in every prompt (impractical at any real scale, and unnecessary
context/cost for small, localized bugs).

### Full-file reading after retrieval
**Problem:** a retrieved chunk is an isolated fragment, missing imports,
sibling functions, and module-level constants it may depend on. **Chosen
approach:** after retrieval, read the *entire current file* for every
unique retrieved `file_path`, and give the LLM that instead of (or in
addition to) the fragment. **Why:** stated directly in the code's own
comment (planner_agent.py lines 207-209) — so the LLM edits real, complete
content instead of reconstructing a whole file from memory of one function.
**Tradeoff:** larger prompts (more tokens/cost/latency) than sending
fragments alone. **Alternative:** send only the retrieved fragments and ask
for a diff/patch instead of a full file (would need diff-application logic
and risks the LLM missing needed context from the rest of the file).

### ReAct instead of one-shot patch generation
**Problem:** a single LLM call has no way to know if its own patch actually
works. **Chosen approach:** wrap generation in a loop that writes the patch,
runs the real tests, and retries with the actual failure fed back if it
didn't work (Part 7). **Why:** turns retries into informed corrections
instead of blind repeats (`ARCHITECTURE.md`'s own stated rationale).
**Tradeoff:** more LLM calls (cost/latency) per run; still bounded by a hard
retry cap, so a genuinely hard bug may exhaust the budget without success.
**Alternative:** a single "one-shot" LLM call with no verification or retry
at all.

### Named tools (`TOOLS` dict)
**Problem:** how should the loop's action surface be organized. **Chosen
approach:** four explicitly named functions in a lookup dict.
**Why:** makes "tool orchestration" a concrete, inspectable, swappable fact
about the code (`ARCHITECTURE.md`'s stated rationale) rather than inlined
ad-hoc calls. **Tradeoff:** the LLM itself never chooses which tool to call
(Part 2's Tool concept) — the sequence is hardcoded Python control flow, a
simpler but less flexible design than letting the model select tools freely.
**Alternative:** let the LLM name which tool to call next (a more literal
"tool-calling agent" pattern), or a framework like LangChain's agent
executor.

### Guardrails as a separate module
**Problem:** how to make write-safety and retry-limits auditable/testable.
**Chosen approach:** a standalone, zero-dependency `guardrails.py` that is
the *only* path to a filesystem write. **Why:** lets every write path and
retry decision be reasoned about and unit-tested independently of the LLM,
retriever, or FastAPI (`ARCHITECTURE.md`'s stated rationale). **Tradeoff:**
an extra indirection layer (`tools.py::write_patch` → `guardrails.py`) for
a single function call. **Alternative:** inline the checks directly into
`tools.py::write_patch` — would work but tangle safety logic with
orchestration.

### Retry budget (hard cap of 3)
**Problem:** how to bound cost/time on a persistently-wrong LLM or
unfixable bug. **Chosen approach:** `RunBudget.max_retries`, clamped with
`min(max_retries, MAX_RETRIES)` regardless of caller input (Part 9).
**Why:** a real, metered, rate-limited API call underlies every attempt.
**Tradeoff:** a genuinely fixable bug that would need a 4th attempt is cut
off. **Alternative:** no hard ceiling, or an adaptive budget based on
confidence/cost signals (not implemented here).

### Timeout (wall-clock + per-LLM-call)
**Problem:** bounding *time*, not just attempt count. **Chosen approach:**
two independent layers — `RunBudget.timeout_seconds` (checked between
attempts) and `LLM_CALL_TIMEOUT_SECONDS` (per individual network call), see
Part 9. **Why:** the code's own comment explains the gap a single timeout
layer would leave (Part 8/9). **Tradeoff:** more configuration surface
(two constants to reason about instead of one). **Alternative:** a single
overall timeout with no per-call granularity (would leave the gap the code
comment explicitly calls out).

### Gemini + Groq fallback
**Problem:** a single free-tier provider's daily quota/outage would stop
the whole system. **Chosen approach:** two-layer fallback — model-level
within Gemini, then provider-level to Groq (Part 8). **Why:** keeps the
pipeline usable at zero cost even if one provider is temporarily
unavailable. **Tradeoff:** more code/complexity (two SDKs, two client
constructors, error aggregation) than a single-provider design.
**Alternative:** a single provider only, or a third-party LLM-routing
service (e.g. OpenRouter) instead of hand-rolled fallback logic.

### FastAPI wrapper
**Problem:** how to expose an already-complete CLI pipeline over HTTP.
**Chosen approach:** a thin route layer with zero business logic (Part 10).
**Why:** keeps the "every module runnable/testable standalone" property
true — the API is optional scaffolding (`ARCHITECTURE.md`'s stated
rationale). **Tradeoff:** none significant at this scope. **Alternative:** a
CLI-only tool with no HTTP layer at all.

### JSON reports
**Problem:** how to make a run's behavior inspectable/auditable after the
fact, not just visible in a terminal. **Chosen approach:** every run writes
a full `history` + result to `reports/{run_id}.json`. **Why:** makes the
ReAct/tool-orchestration claims demonstrable rather than merely described
(`DEMO.md`'s stated rationale for Step D). **Tradeoff:** reports accumulate
on disk indefinitely — no cleanup/rotation logic exists. **Alternative:** an
in-memory-only result with no persistence, or a real database instead of
flat JSON files.

---

# PART 16 — LIMITATIONS / WEAKNESSES

Only real limitations, verified against the actual implementation.

**Repository size / re-indexing cost** → **Why it exists:** `index_repo()`
fully rebuilds the entire ChromaDB collection on *every* `resolve_issue()`
call, embedding every chunk from scratch each time (Part 6/11). → **Impact:**
on a large real-world repo (thousands of functions), every single run would
pay the full re-embedding cost before retrieval even starts, even if only
one file changed. → **Possible improvement:** incremental indexing (only
re-embed changed files, tracked by mtime/hash).

**Context window / prompt size** → **Why it exists:** the prompt includes
the *entire* content of every unique file among the top-k retrieved chunks
(Part 8) — no truncation or size check exists. → **Impact:** a very large
file among the retrieved results could produce a prompt that exceeds the
LLM's context window or becomes expensive/slow to send. → **Possible
improvement:** truncate or summarize large files, or chunk-level (not
whole-file) context for very large files.

**Retrieval quality is a hard ceiling on patch quality** → **Why it
exists:** `top_k=3` is fixed, and there is no fallback/expansion strategy if
the truly relevant chunk isn't in the top 3 (Part 3 §18-19). → **Impact:**
a bug in code that retrieval doesn't rank highly (e.g. a very vaguely worded
bug description, or code whose embedding happens to be distant from the
description's embedding) is simply never shown to the LLM, and essentially
cannot be fixed correctly. → **Possible improvement:** a larger/adaptive
`top_k`, a re-ranking step, or a fallback keyword search alongside semantic
search.

**Chunking limitations (nested defs, huge functions)** — see Part 5's
Limitations section in full: overlapping class/method chunks, no size cap
on very large functions/classes, files that fail `ast.parse` silently
skipped. → **Impact:** duplicate/overlapping retrieval results for
class-heavy code; files with syntax the parser can't handle are invisible
to retrieval with no warning surfaced to the caller.

**Python-only support** → **Why it exists:** `ast` is a Python-specific
stdlib module; `extract_chunks` only processes `.py` files (Part 5/14).
→ **Impact:** a bug in a non-Python file (JS frontend, config, SQL) in a
polyglot repo is invisible to this pipeline entirely. → **Possible
improvement:** add a chunker per language, or a generic tree-sitter-based
chunker.

**Test-suite assumptions** → **Why it exists:** `run_tests()` always runs
`pytest <repo_path> -v` with **no test selection filter** — the *entire*
suite, every time (Part 7/8/24). → **Impact:** a repo with multiple
independent pre-existing failures will always report the overall run as
`"failed"` even for a perfectly correct, targeted patch — demonstrated
directly by this project's own real report in Part 12. It also assumes the
target repo *has* a pytest-discoverable test suite at all — a repo with no
tests, or tests requiring special setup/fixtures/services, isn't handled.
→ **Possible improvement:** an optional test-selection mode targeting just
the bug's own test(s), while keeping the full-suite mode as the default
correct behavior.

**Patch generation reliability / LLM hallucination** → **Why it exists:**
the LLM's output is only checked for path-safety and syntax validity — its
*semantic correctness* is entirely unverified until the real test run (Part
8/9). → **Impact:** the model can misdiagnose a bug (ARCHITECTURE.md's own
worked example: mis-fixing the off-by-one bug on attempt 1), target the
wrong file, or (per the prompt's own instruction, which is not mechanically
enforced) invent behavior not actually present in the shown files.
→ **Possible improvement:** a stricter output schema (e.g. requiring a
unified diff instead of a full file, which is easier to sanity-check
mechanically) or a second LLM call to self-critique before writing.

**Full-file context tradeoff** → **Why it exists:** sending the entire file
(Part 15) avoids diff-application complexity, at the cost of prompt size and
risking the LLM silently altering unrelated code it wasn't supposed to
touch — only a prompt instruction, not a mechanical check, asks it not to
(Part 8). → **Impact:** a "correct" patch to the specific bug could still
introduce an unrelated regression that the whole-suite `run_tests()` would
(correctly) catch, but the guardrails layer would not distinguish "wrong
fix" from "unrelated regression" in its own messaging.

**Retry limitations** → **Why it exists:** hard-capped at 3 attempts, each a
real network call (Part 9). → **Impact:** a genuinely fixable bug that would
need more exploration/attempts than 3 is reported as `"failed"` even though
more attempts might have succeeded. → **Possible improvement:** none
implemented — this is an explicit, deliberate tradeoff (cost/quota safety
over unlimited persistence).

**Security limitations** → **Why it exists:** guardrails cover *filesystem
writes* and *subprocess execution safety* specifically (Part 9) — they do
not cover, for example, arbitrary code the LLM-generated patch itself might
execute once written (the patch becomes real, executable Python that
`run_tests()` then imports and runs). → **Impact:** a maliciously-crafted or
badly hallucinated patch that is syntactically valid Python, and targets a
legitimate in-repo file, would still pass all current guardrails even if its
*logic* were harmful (e.g. `os.system(...)` calls) — there is no static
analysis of the patch's *behavior*, only its *location* and *syntax
validity*. → **Possible improvement:** a stricter sandbox for the test-run
subprocess, or static analysis/allowlisting of what a patch is permitted to
import/call.

**Concurrency** → **Why it exists:** module-level singletons
(`_embedder`, `_client`, `_gemini_client`, `_groq_client`) and a single
shared ChromaDB collection name, with no locking anywhere in the code.
→ **Impact:** two concurrent `/resolve-issue` requests (e.g. two different
repos, or the same repo) would race on the shared `"repo_chunks"`
collection — one run's `index_repo()` could delete/recreate the collection
out from under another run's in-flight `retrieve_context()` call. **Not
clearly established from the codebase** exactly what the resulting failure
mode would look like (an exception, silently wrong results, or a ChromaDB-
level error) — but the code has no mechanism to prevent or detect this race.
→ **Possible improvement:** per-run/per-repo collection namespacing, or a
request queue/lock around indexing.

**Performance** → **Why it exists:** local CPU embedding inference plus a
from-scratch full re-index on every run (see above). → **Impact:** larger
repos would see increasingly slow `resolve_issue()` calls purely from
indexing overhead, independent of LLM latency. → **Possible improvement:**
incremental indexing (see above), or GPU-accelerated embedding.

**API rate limits / free-tier constraints** → **Why it exists:** both LLM
providers are used on their free tiers (`README.md`/`LIBRARIES.md`).
→ **Impact:** heavy usage (many runs, especially with retries) can exhaust
Gemini's daily quota, after which Groq absorbs all traffic until it might
also hit its own limits — the system has no rate-limiting or backoff logic
of its own; a `RuntimeError` simply surfaces once every configured provider
fails. → **Possible improvement:** exponential backoff/retry-after handling
for rate-limit-specific errors (currently, a quota error is treated
identically to any other exception — Part 8).

**Dependency on external LLM providers** → **Why it exists:** the actual
patch-generation step requires a live network call to Gemini or Groq — there
is no local/offline fallback LLM. → **Impact:** the system cannot generate
patches at all without internet access and at least one working provider
(retrieval/embeddings, by contrast, work fully offline after the first
model download — Part 4). → **Possible improvement:** none implemented; an
optional local open-weight model could be added as a further fallback.

**Unpinned dependency versions** → **Why it exists:** `requirements.txt`
lists package names with no version pins (Part 10). → **Impact:** a fresh
`pip install` at a later date could resolve different (possibly breaking)
versions than what `LIBRARIES.md`'s table documents, risking "works on my
machine, not on a fresh clone" drift over time. → **Possible improvement:**
pin exact versions (e.g. via `pip freeze` or a lockfile).

---

# PART 17 — EDGE CASES

For each: what the **current code actually does** — not hypothetical
behavior.

**Malformed repository (e.g. `repo_path` doesn't exist):** `main.py`'s
endpoints check `os.path.isdir(req.repo_path)` and raise
`HTTPException(400, ...)` before calling `resolve_issue`/`index_repo` at
all — caught at the API boundary. The CLI path (`python -m agent.loop`) has
**no such check** — `retriever.index_repo` on a non-existent path would
simply find zero `.py` files via `rglob` and `index_repo` would return `0`
early (line 97-98), with no explicit error.

**Syntax-invalid Python file in the target repo:** `extract_chunks()`
catches `SyntaxError` from `ast.parse` and returns `[]` for that file —
the file is silently excluded from the index, with **no warning or log
message** surfaced anywhere in the code.

**No relevant retrieval result:** if `retrieve_context` returns `[]` (e.g.
nothing was ever indexed, or `top_k` results legitimately come back empty),
`run_react_loop`'s `unique_file_paths` list is empty, so `file_contents` is
empty, and `build_prompt`'s `files_block` falls back to the literal string
`"(no file contents available)"` (planner_agent.py line 145) — the LLM is
still called, just with essentially no grounding context, making a correct
patch very unlikely but not mechanically prevented.

**Empty repository (no `.py` files at all):** `index_repo` returns `0`
immediately (`if not all_chunks: return 0`, lines 97-98) without ever
calling the embedder or touching the collection's contents — the collection
exists but stays empty. A subsequent `retrieve_context` call against it
returns `[]` gracefully (handled by the `except Exception: return []` in
`retrieve_context`, or simply zero results from an empty collection).

**LLM returns malformed PLAN/FILE/CODE:** `parse_structured_response` raises
`PatchParseError`; `run_react_loop` catches this specifically, sets
`last_failure` to a message describing the parse failure (**including the
full raw LLM response**, for maximum diagnostic value on the next attempt),
records `status: "parse_error"`, and **retries** (does not stop the loop) —
consuming one of the limited attempts.

**LLM chooses the wrong file:** **not specifically detected or handled** —
`validate_and_write_patch` only checks the path is *inside the repo root*,
not that it's a "correct" or even a *previously retrieved* file; if the path
is valid and inside the repo, the wrong-file patch is written, and
`run_tests()` will very likely (though not necessarily) still show the
original bug's test failing, which becomes the next attempt's
`last_failure`.

**Invalid generated Python (fails `ast.parse`):** `validate_syntax` returns
`(False, error)`; `validate_and_write_patch` returns that as a guardrail
rejection **without writing anything to disk**; `run_react_loop` sets
`last_failure` to the guardrail's message and retries — the broken code
never reaches the repo at all, so no test run is even attempted that
iteration.

**Path traversal attempt (e.g. `FILE: ../../etc/passwd`):**
`is_path_within_repo` resolves both paths to absolute form and checks
`commonpath` equality; a traversal attempt fails this check, and
`validate_and_write_patch` returns `(False, "Guardrail rejected write:
'<path>' is outside the whitelisted repo root '<repo_root>'")` — nothing is
written; `run_react_loop` retries with this message as `last_failure`.

**Tests time out:** `subprocess.TimeoutExpired` is caught in `run_tests()`
and converted to `(False, f"Test run timed out after {timeout}s: {e}")` —
treated by `run_react_loop` exactly like any other failed test run (sets
`last_failure`, records `status: "tests_failed"`, retries if budget
allows).

**LLM call times out:** each SDK client has an explicit request timeout
(`LLM_CALL_TIMEOUT_SECONDS`, Part 8); a timeout surfaces as an SDK-level
exception, caught inside `call_llm`'s per-model/per-provider
`try/except Exception`, added to the `errors` list, and the fallback chain
continues to the next model/provider exactly as if that attempt had failed
for any other reason (Part 8) — a slow Gemini call doesn't stop Groq from
being tried.

**Gemini unavailable (all models fail):** `call_llm` moves on to Groq
automatically within the same call — no special handling needed in
`run_react_loop`, which only ever sees the eventual success or the combined
`RuntimeError` (Part 8).

**Groq unavailable (only relevant if Gemini also failed):** if Groq's
client exists but its call also raises, that error is added to `errors`
too; since both providers have now been exhausted, `call_llm` raises
`RuntimeError` combining every collected error message. `run_react_loop`
catches this specifically, records `status: "llm_error"`, and **breaks out
of the loop entirely — this attempt is NOT retried**, unlike a parse error
or guardrail rejection (a deliberate distinction: total LLM unavailability
is treated as unrecoverable for this run, not as "try again").

**Max retries exceeded:** `budget.can_retry()` returns `False`; the `while`
loop simply exits; `final_status` remains its initialized value,
`"failed"`; `final_patch` remains `None`. The full `history` of every
attempt made is still returned and still written to the report — nothing
about a failed run is silently dropped.

**Multiple unrelated test failures:** as demonstrated by this project's own
real saved report (Part 12), `run_tests()`'s whole-suite check means any
unrelated pre-existing failing tests in the same repo count against
`"status"` just as much as the bug's own test would — the loop has no way
to distinguish "my patch didn't fix the target bug" from "the target bug is
fixed but something else in this repo is unrelated-ly broken"; both produce
identical `"tests_failed"`/`"failed"` outcomes in the code's own logic.

---

# PART 18 — PRESENTATION SCRIPT

### Slide 1 — Title
"Hi, I'm going to walk you through a project I built: an adaptive,
repo-aware AI agent that finds and fixes bugs in a Python codebase
automatically, using retrieval-augmented generation, an LLM, and a real
test suite as the source of truth."

### Slide 2 — Problem
"Normally, fixing a bug means a human reads the report, hunts through the
codebase for the relevant code, writes a fix, runs the tests, and — if it
didn't work — repeats. I wanted to see how much of that loop I could
automate safely, end to end, not just 'ask an LLM to write some code.'"

### Slide 3 — Solution
"You give it a repo path and a plain-English bug description. It retrieves
the relevant code using embeddings and a vector database, asks an LLM to
write a patch, writes that patch to disk only after it passes a safety
layer, runs the real test suite, and — if it fails — feeds the actual test
failure back into the next attempt and tries again, up to a limit. It's
wrapped in a REST API."

### Slide 4 — Architecture
(pointing at each component as you name it) "Retrieval lives in
`agent/retriever.py` — that's the only file that touches embeddings or the
vector database. The orchestration and LLM calls live in
`agent/planner_agent.py`. Every write to disk goes through
`agent/guardrails.py`, no exceptions. `agent/tools.py` is the small,
explicit set of actions the loop is allowed to take. `agent/loop.py` ties
it together and writes a report. `main.py` is just a thin FastAPI shell
around all of that."

### Slide 5 — RAG
"Every function and class gets parsed with Python's own `ast` module and
chunked along real function/class boundaries — not split by line count,
which could cut a function in half. Each chunk is embedded locally with a
small sentence-transformers model and stored in ChromaDB. When you describe
a bug, that description gets embedded the same way, and the search is on
*meaning*, not keywords — a chunk can rank first even if none of the bug
description's words appear in it."

### Slide 6 — Agent/ReAct
"This isn't just one LLM call. The loop retrieves context, reads the full
file, asks the LLM for a patch, writes it, and runs the actual test suite.
If it fails, the real pytest output — not just 'try again' — becomes part
of the next prompt. That's Thought, Action, Observation, repeating, bounded
by a hard retry cap and a timeout."

### Slide 7 — Guardrails
"Every patch write has to pass two mechanical checks before it ever touches
disk: the target path must resolve inside the repo — so a hallucinated or
malicious path can't escape it — and the code has to parse as valid Python.
On top of that, there's a hard-capped retry limit and a wall-clock timeout
that can't be overridden by a caller, and the test subprocess runs with an
explicit timeout and no shell, so it can't hang forever or be used for
shell injection."

### Slide 8 — Demo
(while running it) "I'm going to point this at a small e-commerce checkout
repo with a seeded ZeroDivisionError. Watch the retrieval step find the
buggy function even though the bug description never mentions its name,
then watch the LLM propose a fix, the guardrails accept it, and the test
suite confirm it."

### Slide 9 — Results
"Every run — success or failure — writes a full JSON report with the entire
step-by-step history, not just a final verdict. That's what makes this
demonstrable rather than just described — you can literally see which tool
ran, what it returned, and why the loop did what it did next."

### Slide 10 — Limitations/Future Work
"To be upfront about the honest limitations: retrieval quality is a hard
ceiling on what the agent can fix — if the relevant code isn't in the top
few results, it's never seen. It's Python-only, since the chunking depends
on Python's own AST. Re-indexing rebuilds the whole vector store from
scratch every run, which wouldn't scale well to a huge repo. And the test
check runs the *entire* suite, which is the structurally correct thing to
do for a regression check, but means unrelated pre-existing failures affect
the reported outcome too."

### 30-second version
"I built an agent that fixes bugs automatically: given a repo and a
plain-English bug description, it retrieves the relevant code with a RAG
pipeline — AST-based chunking, local embeddings, ChromaDB — asks an LLM to
write a patch, applies it through an enforced safety layer, and runs the
real test suite, retrying with the failure fed back if it doesn't pass.
It's a ReAct loop wrapped in a FastAPI REST API, with full JSON audit
reports."

### 1-minute version
Combine Slides 2, 3, and 5: state the problem, the solution end-to-end
(retrieve → generate → guardrail-gated write → test → retry), and the one
concrete RAG detail worth remembering (AST chunking beats line-splitting;
semantic search beats keyword search). Close with: "and it's proven to
generalize — I ran the same, unmodified pipeline against a second,
structurally unrelated repo with different bug types, and it worked the
same way."

### 3-minute version
Slides 1 through 7, spoken at a natural pace, skipping the live demo (state
instead: "I have a live demo I can show if useful") and condensing
Limitations to one sentence: "The main constraints are retrieval quality,
Python-only support, and that it checks the whole test suite rather than
just the one test for the described bug — which is the more correct
behavior, but means unrelated existing failures count too."

### 5-minute version
All 10 slides as written above, including the live demo and the honest
limitations slide in full.

---

# PART 19 — DEMO SCRIPT

This follows `DEMO.md`'s actual recommended sequence — grounded in real,
runnable commands from this codebase.

**COMMAND**: `python -m agent.retriever` (run once, well before presenting,
per `DEMO.md`'s §0 warm-up note)
**WHAT I SHOULD EXPECT**: the `all-MiniLM-L6-v2` model downloads (~90 MB,
first time only) and caches locally.
**WHAT IT MEANS**: every subsequent embedding call in this environment
works fully offline.
**WHAT I SHOULD SAY**: (do this before anyone's watching — no need to
narrate it live.)

---

**COMMAND**: `python -m pytest tests/ -v` and
`python -m pytest sample_repo/ -v` and `python -m pytest library_repo/ -v`
(sanity check, before presenting)
**WHAT I SHOULD EXPECT**: `tests/` all pass (8 tests); `sample_repo/` shows
5 failed, 5 passed; `library_repo/` shows 3 failed, 4 passed — matching
`BUGS.md`'s answer keys exactly.
**WHAT IT MEANS**: the fixtures' seeded bugs are intact and the agent's own
code is healthy, before anyone is watching.
**WHAT I SHOULD SAY**: (pre-flight only, not part of the live narration.)

---

**COMMAND**: `python -m agent.retriever sample_repo "Checking out with an
empty cart crashes with a ZeroDivisionError instead of returning a zero
total."`
**WHAT I SHOULD EXPECT**: a chunk count indexed, then a ranked list of top
matches with distances — `calculate_average_item_price` should rank highly.
**WHAT IT MEANS**: this is the RAG half of the pipeline working in
isolation, with no LLM call involved at all.
**WHAT I SHOULD SAY**: "Notice `calculate_average_item_price` ranks near
the top even though the phrase 'ZeroDivisionError' never appears in the
source — that's semantic similarity, computed locally, no network call."

---

**COMMAND**: `uvicorn main:app --reload`, then open
`http://127.0.0.1:8000/docs`, expand `POST /resolve-issue`, "Try it out",
paste the `sample_repo` ZeroDivisionError request body, Execute.
**WHAT I SHOULD EXPECT**: roughly 10-90 seconds depending on the LLM
provider's response time and how many attempts it takes; a JSON response
with `status`, `attempts`, `final_patch`.
**WHAT IT MEANS**: the full pipeline just ran — retrieval, an LLM call,
guardrail-gated write, and a real pytest run — behind one HTTP request.
**WHAT I SHOULD SAY (while it runs)**: "Behind this call: retrieval, then a
ReAct loop that asks an LLM for a patch, writes it through an enforced
guardrails layer, and runs the real test suite — if it fails, the failure
feeds into the next attempt automatically."
**FALLBACK — if it takes 2+ attempts**: "There it goes retrying — you can
see `attempts` is more than 1; that means the first patch didn't pass, and
its real failure output became part of the next prompt."
**FALLBACK — if Gemini fails and Groq picks up**: "There's the fallback
kicking in — Groq's picking this up now, since Gemini's call didn't
succeed this time."

---

**COMMAND**: open `reports/<run_id>.json` from the response, in an editor.
**WHAT I SHOULD EXPECT**: a `history` array alternating `thought`/`action`/
`observation` entries.
**WHAT IT MEANS**: this is the literal, auditable Thought-Action-Observation
trail — not a description of what ReAct is, but the actual data structure
it produced.
**WHAT I SHOULD SAY**: "Every run leaves this full trail, not just a final
result — you can see exactly which tool ran at each step: retrieve_context,
read_file reading the *full* file, write_patch, run_tests."

---

**COMMAND**: `python demo.py`
**WHAT I SHOULD EXPECT**: console narration through 4 bugs across two
fixture repos — `sample_repo` then `library_repo` — each isolated so only
that bug's test can fail.
**WHAT IT MEANS**: the same, unmodified pipeline resolving bugs of
different types, in different files, in two structurally different
codebases, in one continuous run.
**WHAT I SHOULD SAY going into the second repo**: "Now watch — same
pipeline, completely different codebase: a library lending system instead
of e-commerce. Nothing in `retriever.py`, `planner_agent.py`, or
`guardrails.py` knows or cares which repo it's looking at."
**FALLBACK — if a bug succeeds in 1 attempt (the more likely, and
historically observed, outcome)**: say so plainly — "nailed it in one shot;
LLM output isn't deterministic so this varies run to run" — and, if you
want the retry mechanism visible anyway, open
`agent/planner_agent.py::run_react_loop` and walk through the
`while budget.can_retry(): ... last_failure = test_output` code directly:
"this is the exact code that would run again with the failure fed in, had
this attempt failed — same mechanism, this run just didn't need it."
**FALLBACK — nondeterministic output in general**: never promise a specific
number of attempts or a guaranteed retry live; the honest framing (per
`DEMO.md`) is that first-attempt success is the good, normal case, and the
retry mechanism *exists and runs the same code path regardless of outcome*.

---

**COMMAND**: `python -m agent.guardrails`
**WHAT I SHOULD EXPECT**: four printed lines — a valid in-repo write
succeeding, an invalid-syntax write rejected, a path-outside-repo write
rejected, and a retry-cap demo.
**WHAT IT MEANS**: this is the safety layer demoed in complete isolation,
no LLM or repo involved at all.
**WHAT I SHOULD SAY**: "This is what I'd point to for an AI-safety
question. Every patch write goes through this: the path must resolve
inside the repo, the code must parse as valid Python first — mechanically
checked, not just requested in the prompt."

---

**FALLBACK TABLE (from `DEMO.md`, condensed)**:

| Situation | What to do |
|---|---|
| Both LLM providers fail | Fall back to a pre-saved `reports/*.json` from a prior run; say plainly it's a saved run, not live. |
| A run needs more than 2 attempts and still fails | This is honest, real agent behavior — narrate *why* (open the `history`, point at what kept failing) rather than hiding it. |
| Model downloads live during the demo | You skipped the warm-up run — explain the one-time-download caveat once and move on. |
| Demoing a bug directly against a fixture repo (not via `demo.py`) reports "failed" | Expected — `run_tests()` checks the whole suite and the other seeded bugs are still present; use `demo.py` for any live isolated-bug run, or explain this nuance as proof you understand the tool's real semantics. |

---

# PART 20 — VIVA / INTERVIEW QUESTIONS

## LEVEL 1 — Basic

**Question:** What does this project do, in one sentence?
**Short answer:** Given a repo and a plain-English bug description, it
retrieves relevant code, uses an LLM to generate a patch, writes it under a
safety layer, runs the real tests, and retries with failure feedback if
needed.
**Deeper answer:** See Part 1's "2-minute explanation."
**Where in my code:** `agent/loop.py::resolve_issue`.
**Potential follow-up:** What's the actual output format?

**Question:** What are the main technologies used?
**Short answer:** FastAPI, ChromaDB, sentence-transformers, Gemini/Groq
SDKs, Python's `ast`, pytest.
**Deeper answer:** See Part 1 §6.
**Where in my code:** `requirements.txt`.
**Potential follow-up:** Why these specifically, not alternatives?

**Question:** Is this project fully autonomous?
**Short answer:** It autonomously retries and self-corrects within one run,
but it's still a human-triggered process (an HTTP request or CLI call) with
a hard-capped, bounded retry budget — not an unsupervised, indefinitely-
running agent.
**Deeper answer:** See Part 24's "claiming fully autonomous" entry.
**Where in my code:** `main.py`'s endpoints; `agent/guardrails.py::RunBudget`.
**Potential follow-up:** What triggers a run?

## LEVEL 2 — Project understanding

**Question:** Walk me through what happens when I call `/resolve-issue`.
**Short answer:** See Part 12's full 26-step trace.
**Deeper answer:** Part 12.
**Where in my code:** `main.py` → `agent/loop.py` → `agent/planner_agent.py`.
**Potential follow-up:** What if the bug description is vague?

**Question:** What does a run's JSON report contain?
**Short answer:** `run_id`, `repo_path`, `bug_description`, `status`,
`attempts`, `max_retries`, `final_patch`, `history`, `elapsed_seconds`.
**Deeper answer:** `agent/loop.py::resolve_issue`, lines 38-48.
**Where in my code:** `reports/{run_id}.json`.
**Potential follow-up:** Is the report ever used as input to anything else?
(No — Part 2's Feedback loop concept confirms it's display/audit-only.)

**Question:** Why does `sample_repo/` have multiple seeded bugs instead of
just one?
**Short answer:** To demonstrate `run_tests()`'s correct whole-suite
regression behavior, and to give a richer demo across different bug types.
**Deeper answer:** Part 12/17/24.
**Where in my code:** `sample_repo/BUGS.md`.
**Potential follow-up:** What happens if you fix one bug but leave the
others?

## LEVEL 3 — RAG

**Question:** What problem does RAG solve here?
**Short answer:** The LLM has never seen this specific repo; RAG grounds
its patch in the actual current file contents.
**Deeper answer:** Part 3 §1-2.
**Where in my code:** `agent/retriever.py`.
**Potential follow-up:** Why not just send the whole repo in the prompt?

**Question:** What's retrieved, and what's generated?
**Short answer:** Retrieved: top-3 code chunks + their full files.
Generated: the plan, file choice, and corrected code.
**Deeper answer:** Part 3 §3.
**Where in my code:** `retriever.retrieve_context` vs.
`planner_agent.call_llm`.
**Potential follow-up:** What if retrieval returns nothing relevant?

**Question:** Why read full files after retrieving chunks?
**Short answer:** A chunk alone lacks imports/sibling functions/module
constants the LLM needs to write a correct, complete patch.
**Deeper answer:** Part 3 §17.
**Where in my code:** `run_react_loop`, lines 207-219.
**Potential follow-up:** Doesn't that make the prompt very large?

## LEVEL 4 — Embeddings

**Question:** What is an embedding, in your own words?
**Short answer:** A vector of numbers representing a text's meaning, such
that similar meanings produce nearby vectors.
**Deeper answer:** Part 4.
**Where in my code:** `agent/retriever.py::get_embedder`.
**Potential follow-up:** What's the dimensionality here?

**Question:** Do embeddings require a network call in this project?
**Short answer:** No — `sentence-transformers` runs locally after a
one-time model download.
**Deeper answer:** Part 4.
**Where in my code:** `get_embedder()`, lines 23-27.
**Potential follow-up:** What happens the very first time it's used?

**Question:** What distance metric is being used for similarity?
**Short answer:** Not explicitly configured in this code — it's whatever
ChromaDB's default is for a collection created without an explicit space
setting.
**Deeper answer:** Part 4's final paragraph — labeled explicitly as "not
clearly established from the codebase."
**Where in my code:** `retriever.py::index_repo`'s
`create_collection` call has no `metadata={"hnsw:space": ...}` argument.
**Potential follow-up:** How would you find out for certain? (Read
ChromaDB's own source/docs for its default, or explicitly configure and
test it.)

## LEVEL 5 — Agents/ReAct

**Question:** What makes this an "agent" rather than a single LLM call?
**Short answer:** It takes actions (writes, tests) and reacts to their real
outcome, retrying with evidence — not just producing one static answer.
**Deeper answer:** Part 2's Agent vs normal LLM call concept.
**Where in my code:** `run_react_loop`.
**Potential follow-up:** Does the LLM choose which tool to call?

**Question:** Does the LLM decide the control flow?
**Short answer:** No — the sequence of tool calls is hardcoded Python
control flow; the LLM only fills in plan/file/code content within that
fixed sequence.
**Deeper answer:** Part 7's Tool orchestration section.
**Where in my code:** `run_react_loop`, the `while budget.can_retry()` loop
structure itself.
**Potential follow-up:** How would you change this to let the LLM pick
tools?

**Question:** What are the four tools, and which one is riskiest?
**Short answer:** `retrieve_context`, `read_file`, `write_patch`,
`run_tests`; `write_patch` is riskiest since it's the only one that mutates
the filesystem based on model output.
**Deeper answer:** Part 7's per-tool breakdown.
**Where in my code:** `agent/tools.py`.
**Potential follow-up:** What guards `write_patch` specifically?

## LEVEL 6 — Python/AST

**Question:** What is an AST, and why use it here?
**Short answer:** A tree representation of code's real grammatical
structure; used to chunk code along exact function/class boundaries.
**Deeper answer:** Part 5.
**Where in my code:** `extract_chunks()`.
**Potential follow-up:** What happens to a file with a syntax error?

**Question:** What node types does `extract_chunks` look for?
**Short answer:** `ast.FunctionDef`, `ast.AsyncFunctionDef`, `ast.ClassDef`.
**Deeper answer:** Part 5.
**Where in my code:** retriever.py line 61.
**Potential follow-up:** What about nested functions/methods inside a
class?

**Question:** Where else is `ast` used in this project, besides chunking?
**Short answer:** In `guardrails.py::validate_syntax`, to check that
LLM-generated code is syntactically valid before writing it to disk — a
completely separate use of the same stdlib function.
**Deeper answer:** Part 5's "ast.parse()" entry.
**Where in my code:** `guardrails.py` line 31.
**Potential follow-up:** Does syntax validity guarantee correctness? (No —
only that it parses; semantic correctness is unverified until tests run.)

## LEVEL 7 — FastAPI

**Question:** What does `main.py` actually do?
**Short answer:** Three thin HTTP routes delegating directly to
already-independently-runnable functions in `agent/`.
**Deeper answer:** Part 10's `main.py` writeup.
**Where in my code:** `main.py`.
**Potential follow-up:** Is `/resolve-issue` synchronous?

**Question:** How does request validation work here?
**Short answer:** Pydantic `BaseModel` subclasses (`IndexRepoRequest`,
`ResolveIssueRequest`) — FastAPI validates automatically before the route
body runs.
**Deeper answer:** Part 2's Pydantic concept.
**Where in my code:** `main.py` lines 25-32.
**Potential follow-up:** What HTTP status code results from a missing
field?

**Question:** Does `/resolve-issue` block until the whole run finishes?
**Short answer:** Yes — it's a direct, synchronous function call with no
background-job/polling pattern.
**Deeper answer:** Part 2's REST API concept.
**Where in my code:** `main.py::resolve_issue_endpoint`.
**Potential follow-up:** How would you make this async/non-blocking?

## LEVEL 8 — Security

**Question:** How do you prevent the LLM from writing outside the target
repo?
**Short answer:** `is_path_within_repo` resolves both paths to absolute
form and checks `os.path.commonpath` equals the repo root exactly.
**Deeper answer:** Part 9's Path whitelist section.
**Where in my code:** `guardrails.py` lines 16-25.
**Potential follow-up:** What about symlinks? (**Not clearly established
from the codebase** — the code doesn't explicitly resolve symlinks, e.g.
via `os.path.realpath`; `os.path.abspath` alone doesn't follow symlinks.)

**Question:** How do you prevent shell injection?
**Short answer:** `subprocess.run` is called with an argument list and
`shell=False`, so no shell ever parses `repo_path` as a command string.
**Deeper answer:** Part 9's Subprocess timeout section.
**Where in my code:** `agent/tools.py::run_tests`, line 44.
**Potential follow-up:** What if `repo_path` itself contains malicious
content?

**Question:** What stops the LLM from writing genuinely harmful, but
syntactically valid, code?
**Short answer:** Nothing mechanically — guardrails check *location* (path
whitelist) and *syntax validity*, not the *behavior* of the code itself.
**Deeper answer:** Part 16's Security limitations entry.
**Where in my code:** `guardrails.py::validate_and_write_patch`.
**Potential follow-up:** How would you add that kind of check?

## LEVEL 9 — Architecture/design

**Question:** Why is `guardrails.py` a separate module with zero
dependencies?
**Short answer:** So every write and retry decision can be reasoned about
and unit-tested completely independently of the LLM, retriever, or
FastAPI.
**Deeper answer:** Part 15's Guardrails-as-a-module entry.
**Where in my code:** `guardrails.py` imports only `ast`, `os`, `time`.
**Potential follow-up:** What would break if you merged it into
`tools.py`?

**Question:** Why does `resolve_issue` live in a separate file from
`run_react_loop`?
**Short answer:** So run-level bookkeeping (run IDs, timing, report
writing) doesn't tangle with the single-attempt-cycle logic, and so future
callers of the loop could skip report-writing if they wanted.
**Deeper answer:** Part 15's ReAct entry / Part 10's `loop.py` writeup.
**Where in my code:** `agent/loop.py` vs. `agent/planner_agent.py`.
**Potential follow-up:** What does `loop.py` add on top of
`run_react_loop`'s return value?

**Question:** How would this system scale to a large, real-world
monorepo?
**Short answer:** It wouldn't, without changes — full re-indexing on every
run, a single shared ChromaDB collection, and no incremental indexing are
all real bottlenecks (Part 16).
**Deeper answer:** Part 16's Repository size / Performance entries.
**Where in my code:** `retriever.py::index_repo`.
**Potential follow-up:** What's the first change you'd make?

## LEVEL 10 — Advanced/challenging

**Question:** Two concurrent `/resolve-issue` requests come in for
different repos — what happens?
**Short answer:** They'd race on the same shared `"repo_chunks"`
collection and module-level singleton clients — one run's re-indexing could
invalidate another's in-flight retrieval. Not handled by the current code.
**Deeper answer:** Part 16's Concurrency entry.
**Where in my code:** `retriever.py`'s module-level `_client`/`_embedder`
globals and fixed `COLLECTION_NAME`.
**Potential follow-up:** How would you fix this?

**Question:** How do you know the LLM's patch is *semantically* correct,
not just syntactically valid?
**Short answer:** You don't, until `run_tests()` runs — that's the entire
point of the ReAct loop's Observation step; it's the only ground-truth
signal in the system.
**Deeper answer:** Part 7's `run_tests` writeup, Part 16's Patch generation
reliability entry.
**Where in my code:** `run_react_loop`, lines 272-292.
**Potential follow-up:** What if the target repo's tests are themselves
wrong/incomplete?

**Question:** The retry loop hit `last_failure` twice with the exact same
error — is there any detection of a stuck loop?
**Short answer:** **Not clearly established from the codebase** — there is
no explicit check for "this failure is identical to the last one"; the loop
simply keeps consuming attempts until `budget.can_retry()` is `False`,
regardless of whether progress is being made between attempts.
**Deeper answer:** Part 9's Hard retry cap section — the cap bounds *cost*,
not *progress*.
**Where in my code:** `run_react_loop`'s `while budget.can_retry():` body.
**Potential follow-up:** How would you detect and short-circuit a stuck
loop?

**Question:** Why full-file replacement instead of a diff-based patch
format?
**Short answer:** Simplicity — avoids implementing diff-application logic —
at the cost of larger prompts/responses and a purely prompt-level (not
mechanical) guarantee that unrelated code isn't altered.
**Deeper answer:** Part 15's Full-file reading entry, Part 16's Full-file
context tradeoff entry.
**Where in my code:** `PATCH_PROMPT_TEMPLATE`'s `CODE:` instruction.
**Potential follow-up:** What would a diff-based version need to add?

---

# PART 21 — "IF THEY ASK WHY?"

**Why RAG?** The LLM has never seen this specific, current repo — RAG
supplies the actual file contents it needs to write a grounded, real patch
instead of hallucinating plausible-looking code (Part 3 §1-2).

**Why not fine-tuning?** Fine-tuning bakes knowledge into the model's
weights at training time — it would go stale the moment the repo changes,
and would need to be redone for every different target repo. RAG stays
current automatically because it retrieves live data at request time, no
retraining needed (Part 3 §20).

**Why embeddings?** They let "how relevant is this code to this bug
description" be a computable numeric comparison (vector distance) instead
of a manual or keyword-based guess (Part 2/4).

**Why ChromaDB?** Zero-infrastructure, embeddable, local, persistent vector
search — matches the project's "100% local/free, no Docker" goal (Part 14).

**Why AST?** Guarantees every retrieved chunk is a complete, coherent
function/class, and separately, guarantees LLM-generated code is
syntactically valid before it's ever written to disk — both uses rely on
Python's own real grammar rather than approximations (Part 5).

**Why not line-based chunking?** It can cut a function in half, producing
incomplete, incoherent chunks that are useless for an LLM to reason about
or edit (Part 5).

**Why ReAct?** A single LLM call can't verify its own patch actually works
— wrapping it in a Thought/Action/Observation loop lets the system act,
observe the real test result, and retry with concrete evidence instead of
blindly repeating (Part 7/15).

**Why not just call the LLM once?** A one-shot call has no way to confirm
correctness or self-correct if wrong — this project's whole value
proposition (self-correcting, test-verified patches) depends on the loop
(Part 2's Agent vs normal LLM call concept).

**Why use tools?** They make the agent's action surface explicit,
inspectable, and swappable — a fixed `TOOLS` dict rather than ad-hoc
function calls scattered through the loop (Part 15).

**Why read the entire file after retrieval?** A retrieved chunk alone lacks
imports, sibling functions, and module-level constants the LLM needs to
write a correct, complete patch — stated directly in the code's own
comment (Part 3 §17).

**Why Gemini?** It's the primary provider, chosen for having a usable free
tier, keeping the pipeline free to run (Part 14).

**Why Groq?** A second, independent free-tier provider used as fallback, so
Gemini's specific quota/outage doesn't stop the whole system (Part 14).

**Why two providers?** Free-tier LLM APIs have daily quotas; a
single-provider design would simply stop working once that quota is hit —
two independent providers make that much less likely to happen
simultaneously (Part 2's model fallback concept).

**Why local embeddings?** Zero marginal cost and works offline after the
one-time model download — no network call or per-embedding charge for the
retrieval half of the pipeline (Part 4/14).

**Why FastAPI?** Type-annotated request models give automatic validation
and an interactive Swagger UI "for free," directly used throughout the
project's own demo script (Part 14).

**Why pytest?** It's the de facto standard Python test runner, and most
real Python repos are already pytest-compatible, making the agent broadly
applicable rather than tied to one project's custom test format (Part 14).

**Why guardrails?** Because LLM output is untrusted text that can be
broken, mistargeted, or in principle malicious — guardrails are mechanical,
code-level checks that don't rely on the model behaving correctly (Part 9).

**Why AST validation (of generated code)?** A syntactically broken write
would leave the file un-importable, breaking every subsequent test run
(this bug's and unrelated ones) with an opaque `SyntaxError` instead of a
clean, attributable result (Part 9).

**Why path whitelist?** The LLM's `FILE:` field is model-generated text,
not a validated identifier — without a mechanical check, a hallucinated or
malicious path could be written to directly (Part 9).

**Why retry limit?** Each attempt is a real, metered API call; without a
cap, a persistently-wrong LLM or an unfixable bug description would retry
forever and could exhaust a free-tier daily quota on one stuck run (Part 9).

**Why timeout?** A retry-count cap alone bounds *attempts*, not *time* — a
slow provider could still keep a "bounded" run running indefinitely in
wall-clock terms without a separate timeout (Part 9).

**Why `shell=False`?** Passing an argument list instead of a shell command
string means the OS never invokes a shell to interpret the string at all —
there's no injection surface to close because there's no shell in the loop
(Part 9).

**Why separate modules (`retriever.py`, `tools.py`, `guardrails.py`,
`planner_agent.py`, `loop.py`)?** Each has exactly one job and one set of
things it depends on — `retriever.py` is the only file that knows
embeddings/ChromaDB exist; `guardrails.py` is the only file with zero
dependencies on the rest of the project; `planner_agent.py` is the only
file that knows an LLM exists. This isolation is what makes every module
independently runnable and testable (stated directly and repeatedly in
`ARCHITECTURE.md`, and verified true by this document's own file-by-file
inspection in Part 10).

---

# PART 22 — TERMINOLOGY CHEAT SHEET

| Term | One-line meaning | How it appears in my project |
|---|---|---|
| LLM | A model that generates text given text input | Gemini/Groq, called in `call_llm()` |
| Generative AI | AI that creates new content, not just classifies | The LLM's generated patch code |
| Prompt | The text instructions/context given to an LLM | `PATCH_PROMPT_TEMPLATE` / `build_prompt()` |
| LLM API | A hosted service for calling an LLM over a network | `google-genai`, `groq` SDKs |
| Embedding | A numeric vector representing text meaning | `embedder.encode(...)` |
| Vector | An ordered list of numbers (the embedding's form) | 384-float lists stored in ChromaDB |
| Semantic similarity | Closeness of meaning, not literal words | ChromaDB's nearest-neighbor query |
| Vector database | A DB built for nearest-neighbor search over vectors | ChromaDB |
| ChromaDB | The specific local, embedded vector DB used here | `chromadb.PersistentClient` |
| RAG | Retrieve relevant info, then generate grounded output | Retrieval (`retriever.py`) + generation (`call_llm`) |
| Retrieval | Finding existing relevant info | `retrieve_context()` |
| Generation | Producing new output text | `call_llm()`'s response |
| Chunking | Splitting a document into retrievable pieces | `extract_chunks()` |
| AST | A tree representation of code's grammatical structure | `ast.parse`, used twice (chunking + validation) |
| AI Agent | A system that acts, observes, and reacts in a loop | `run_react_loop()` |
| Tool | A named callable action the agent can invoke | `TOOLS` dict (4 tools) |
| Tool orchestration | Control logic deciding which tool runs when | `run_react_loop`'s fixed sequence |
| ReAct | Thought → Action → Observation, repeating | The whole retry loop's structure |
| Thought/Action/Observation | The three repeating ReAct steps | `history` entries tagged with `step` |
| Feedback loop | Output feeding back as input to the next cycle | `last_failure` fed into the next prompt |
| Guardrails | Mechanically enforced safety/limit checks | `agent/guardrails.py` |
| API | A defined way for software to call other software | FastAPI routes + LLM SDKs |
| REST API | An HTTP-method/URL-based API convention | `main.py`'s three routes |
| HTTP | The request/response web protocol | Uvicorn serves it; SDKs call over it |
| FastAPI | A Python web framework using type hints + Pydantic | `main.py::app` |
| Uvicorn | The ASGI server that actually serves FastAPI apps | `uvicorn main:app --reload` |
| Pydantic | Type-annotated data validation library | `IndexRepoRequest`, `ResolveIssueRequest` |
| pytest | A Python test framework | Both this project's own tests and `run_tests()` |
| subprocess | Running a separate OS process from Python | `run_tests()`'s `subprocess.run` |
| Environment variables | Runtime config/secrets outside source code | `GeminiAPI`, `GroqAPI` via `.env` |
| Model fallback | Auto-trying an alternative model/provider on failure | `call_llm()`'s Gemini→Gemini→Groq chain |
| top-k | Return only the k closest/most relevant results | `top_k=3` default everywhere |
| Distance | A numeric closeness score between two vectors | `results["distances"]` from ChromaDB |
| Collection | A named group of vector records in ChromaDB | `"repo_chunks"` |
| Chunk | One retrievable unit (here: one function/class) | Output of `extract_chunks()` |
| Wall-clock timeout | A real-time (not attempt-count) limit | `RunBudget.timeout_seconds` |
| Path whitelist | Restricting writes to inside an allowed directory | `is_path_within_repo()` |

---

# PART 23 — 5-MINUTE REVISION SHEET

**Project purpose:** automate finding + fixing a Python bug given a repo
path and a plain-English description, verified by real tests, with
mechanical safety checks on every write.

**Architecture:** `retriever.py` (RAG) → `planner_agent.py` (ReAct loop +
LLM) → `tools.py` (4 named actions) → `guardrails.py` (the only path to
disk) → `loop.py` (`resolve_issue`, writes the report) → `main.py`
(FastAPI shell).

**Key technologies:** FastAPI/Uvicorn/Pydantic (API), `ast` (chunking +
patch validation), sentence-transformers `all-MiniLM-L6-v2` (local
embeddings), ChromaDB (local vector DB), Gemini + Groq (LLM, with
fallback), pytest/subprocess (ground-truth test check).

**RAG flow:** AST-chunk every `.py` file → embed locally → store in
ChromaDB → embed the bug description the same way → top-3 nearest chunks
→ read the *full* files those chunks live in → feed into the LLM prompt.

**Embedding, one line:** text → 384-number vector via a local
sentence-transformers model; similar meaning → nearby vectors; no network
call needed after the first model download.

**AST, one line:** `ast.parse()` turns source into a tree; chunk exactly at
`FunctionDef`/`AsyncFunctionDef`/`ClassDef` boundaries — guarantees complete,
coherent chunks, unlike line-splitting; also used separately to validate
LLM-generated code before writing it.

**ReAct, one line:** Thought → Action (call a tool) → Observation, logged
explicitly in every report's `history`; retries feed the *real* pytest
failure output into the next prompt, not just "try again."

**Tools:** `retrieve_context` (search), `read_file` (unguarded read),
`write_patch` (guardrail-gated write — the only risky one), `run_tests`
(subprocess pytest run, timeout + `shell=False`).

**Guardrails:** path whitelist (`commonpath` check) + `ast.parse` syntax
validation before any write; hard retry cap (clamped to 3, regardless of
caller input); wall-clock timeout; per-LLM-call timeout; subprocess timeout
+ no shell — ever.

**LLM flow:** `build_prompt` → `call_llm` (Gemini `gemini-3-flash-preview` →
`gemini-3.1-flash-lite` → Groq `llama-3.3-70b-versatile`) →
`parse_structured_response` (regex, PLAN/FILE/CODE) → guardrail-gated write
→ test.

**Retry flow:** parse error → retry with the parse error as feedback;
guardrail rejection → retry with the rejection message as feedback; tests
fail → retry with the real pytest output as feedback; LLM totally
unavailable → stop immediately, no retry; budget exhausted → stop,
`status: "failed"`.

**Key files:** `agent/retriever.py`, `agent/tools.py`,
`agent/guardrails.py`, `agent/planner_agent.py`, `agent/loop.py`, `main.py`.

**Key functions:** `extract_chunks`, `index_repo`, `retrieve_context`,
`is_path_within_repo`, `validate_and_write_patch`, `RunBudget`, `call_llm`,
`parse_structured_response`, `run_react_loop`, `resolve_issue`.

**Important limitations:** retrieval quality is a hard ceiling on fixability;
Python-only (AST-dependent); full re-index every run (no incremental
indexing, doesn't scale to huge repos); whole-suite test check means
unrelated pre-existing failures count against the result; patch semantic
correctness is only verified by the actual test run, not by any static
check; unpinned dependency versions.

## 15 most likely questions + short answers

1. **What does this project do?** Automates bug-fixing: retrieve relevant
   code, LLM writes a patch, guardrails validate it, tests confirm it,
   retry with real failure feedback if not.
2. **What makes this "agentic"?** It acts (writes/tests) and reacts to the
   real outcome in a loop — not a single LLM call.
3. **What is RAG here, concretely?** AST-chunked code, embedded locally,
   stored in ChromaDB, retrieved by semantic similarity to the bug
   description.
4. **Why AST chunking over line-splitting?** Guarantees complete,
   coherent function/class chunks instead of arbitrary, possibly
   mid-function slices.
5. **What's an embedding, simply?** A vector of numbers representing
   meaning, where similar meanings are numerically close.
6. **Do embeddings need internet?** Only once, to download the model; after
   that, fully local/offline.
7. **What are the guardrails?** Path whitelist + AST syntax validation
   before every write; hard retry cap; wall-clock and per-call timeouts;
   subprocess timeout with `shell=False`.
8. **Why two LLM providers?** Free-tier quota resilience — Gemini primary,
   Groq fallback, plus a within-Gemini model fallback too.
9. **What are the four tools?** `retrieve_context`, `read_file`,
   `write_patch`, `run_tests`.
10. **What happens if a patch fails tests?** The real pytest output becomes
    part of the next attempt's prompt, and the loop retries, up to the
    budget.
11. **What's the hard retry cap, and can a caller override it?** 3, and no
    — clamped server-side with `min(max_retries, MAX_RETRIES)` regardless
    of what's requested.
12. **Why does `run_tests` run the whole suite, not just the bug's test?**
    That's the structurally correct regression check — but it means
    unrelated pre-existing failures also affect the reported outcome.
13. **What's the biggest limitation?** Retrieval quality caps what can be
    fixed — if the relevant code isn't in the top-3 results, it's never
    seen.
14. **Is this production-ready?** No — no auth, no concurrency handling, no
    dependency pinning, and no static behavioral check on generated code
    beyond syntax; it's a working prototype/demo project.
15. **How do you know a patch is actually correct, not just plausible?**
    Only the real `pytest` run confirms it — nothing before that point
    verifies semantic correctness, only path safety and syntax validity.

---

# PART 24 — THINGS I MUST NOT SAY

❌ **Don't say:** "The LLM directly edits files."
✅ **Say instead:** "The LLM only produces text; `guardrails.py` is the only
code path that actually writes to disk, and only after validating the
path and syntax."

❌ **Don't say:** "Retrieval searches raw keywords in the code."
✅ **Say instead:** "Retrieval compares embeddings — it matches on semantic
meaning, which is why it can find the right function even when the bug
description shares no literal words with the code."

❌ **Don't say:** "Tests only run the test for the specific bug I
described."
✅ **Say instead:** "`run_tests()` runs the target repo's *entire* pytest
suite every time — that's the correct regression-check behavior, but it
means unrelated pre-existing failures in the same repo also count against
the reported result." (This is directly demonstrated by this project's own
real saved report — Part 12.)

❌ **Don't say:** "Retries always happen" / "you'll always see it fail once
and retry."
✅ **Say instead:** "The retry mechanism exists and runs the exact same code
path regardless of outcome, but LLM output isn't deterministic — a
first-attempt success is the normal, expected case in my own verification
runs, not a failure of the retry feature."

❌ **Don't say:** "This is a fully autonomous system" (unqualified).
✅ **Say instead:** "It's self-correcting within one bounded run — it
retries and adapts based on real test feedback — but every run is
triggered by a human request and capped by a hard retry/timeout budget, not
an unsupervised, indefinitely-running agent."

❌ **Don't say:** "Security is absolute" / "the system can't be tricked into
doing something harmful."
✅ **Say instead:** "The guardrails mechanically prevent writes outside the
repo and syntactically invalid code — they don't statically analyze
whether a syntactically valid patch's *behavior* is safe; that's a real,
acknowledged gap, not a solved problem."

❌ **Don't say:** "This is production-ready."
✅ **Say instead:** "This is a working prototype that demonstrates the
architecture end-to-end — it doesn't have auth, concurrency safety,
pinned dependencies, or a report-cleanup policy, all of which a
production version would need."

❌ **Don't say:** "The agent chooses which tool to call, like a true
autonomous tool-calling agent."
✅ **Say instead:** "The sequence of tool calls is fixed Python control flow
in `run_react_loop` — the LLM only fills in the plan/file/code content
within that fixed sequence, it doesn't select which tool runs next."

❌ **Don't say:** "It always fixes the bug correctly."
✅ **Say instead:** "Correctness is only verified by the real test run — the
system can misdiagnose a bug, target the wrong file, or exhaust its retry
budget without success, and I have real evidence of a run reporting
`'failed'` in my own reports directory." (Reference Part 12's real trace if
pushed for specifics.)

❌ **Don't say:** "Embeddings and the vector search use cosine similarity"
(stated as certain fact).
✅ **Say instead:** "ChromaDB computes the actual distance internally; my
code never explicitly configures the metric, so I'd want to check ChromaDB's
own default rather than assert a specific one from memory."

❌ **Don't say:** "This works on any programming language."
✅ **Say instead:** "This is Python-only — chunking depends on Python's own
`ast` module, and only `.py` files are indexed at all."

