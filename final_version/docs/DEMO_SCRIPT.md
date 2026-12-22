# Demo Script

Exact steps for presenting the project, plus every alternative way to show it.
Pick a **track** by the time you have. Commands are for PowerShell on Windows
from the `final_version/` folder.

---

## 0. Preparation (do this 30 minutes before, not live)

1. **Install & start**
   ```powershell
   cd "<project>\final_version"
   pip install -r requirements.txt
   uvicorn app.main:app --port 8000
   ```
   Leave this terminal visible but small; it is your fallback log.
2. **Open** `http://127.0.0.1:8000/` in a clean browser window (zoom 90–100 %, full screen).
3. **Health chips (top bar)** should read: Gemini key set · Groq key set · sandbox: auto (docker down → local, or *docker up*) · embedder: … · planner: auto.
   * amber `embedder: hashing-384` = sentence-transformers couldn’t load. Fine, but know it (see §6 Q&A).
   * amber sandbox chip = Docker not running. Start Docker Desktop beforehand if you want to say “isolated container”; otherwise say “local, with a warning, by design”.
4. **Warm up** (first run loads models, ~15 s): run any scenario once with provider **offline mock**. Then clear nothing — History will show it, which is fine.
5. **Do one real run** with *auto* provider to confirm the API keys work and quota remains (e.g. `Empty cart crashes checkout`). If it fails with quota errors, use **Plan B** (§5).
6. **Pre-pick runs for replay** (History tab) that look good: one with a retry, one verified first try. Note their ids; deep link: `http://127.0.0.1:8000/#run=<id>&fast`.
7. Close other heavy apps; disable notifications.

**Checklist:** server up ✔ · health chips read ✔ · a real run succeeded ✔ · replay link works ✔ · `docs/` tabs open for Q&A ✔.

---

## 1. The 30-second pitch

> “You describe a bug in plain English. The agent finds the code, writes a minimal patch, **proves it by running your tests in a sandbox**, and commits it on its own branch. And you can **watch every layer work** — including the model typing the patch — with a token meter, because LLM tokens are the scarce resource.”

Three things to land: **(1)** it’s grounded in test evidence, not just similarity search; **(2)** it only claims “verified” when a test proves it; **(3)** it’s transparent and cheap (≈2 LLM calls, ≈2k tokens per fix).

---

## 2. Track A — 5 minutes (the “wow” run)

| Step | Do | Say | What the audience sees |
|---|---|---|---|
| 1 | Sidebar → **Scenarios** → *Bank package* → **“Month-end balance misses the last day”** (hard, cross-file). Don’t run yet. | “The issue talks about *statements and closing balances*. The bug is actually in `ledger.py`, two files away, with different vocabulary.” | Issue text in the welcome panel |
| 2 | Provider **auto**, attempts 3 → **Run pipeline on this bug**. | “Watch the strip on top and the cards below.” | Strip lights up node by node |
| 3 | While running, point at **Baseline** card. | “First it runs the tests *before touching anything*: 15 tests, 6 already failing.” | `15 tests: 9 pass, 6 fail` |
| 4 | **Grounding** card (green “novel” badge). Open it. | “It matched my sentence to the failing test `closing_balance_counts_last_day` and read the traceback. Zero LLM tokens. This is the novelty: the test run *localizes* the bug.” | Target ★, score bars, suspect `build_statement` |
| 5 | **Retrieve** card / Retrieval tab. | “Six retrievers vote; the grounded one has the highest weight. The root cause `balance_at` was pulled in through the call graph.” | Ranks and source badges |
| 6 | **Plan** card. | “No planner LLM call: ‘built from execution evidence — 0 tokens’.” | badge |
| 7 | Inspector **Live code** | “Here is the model writing the patch, token by token. Tick *show the exact prompt* — nothing hidden.” | Streaming SEARCH/REPLACE block |
| 8 | Inspector flips to **Diff**, then **Tests** | “One line changed. Before/after: ★ target now green, no other test changed.” | Diff `<` → `<=`; matrix |
| 9 | **Report** tab | “VERIFIED — a test proves it. Tokens: about 1.9k total. Committed on a new branch.” | Verdict, token count, answer-key ✓ |

Total runtime ≈ 15–25 s. If it’s slow, narrate the baseline/grounding ideas while it runs.

---

## 3. Track B — 10 minutes (adds retry + honesty)

Do Track A (3–4 min), then:

**B1. A retry, live.** Select **Shop checkout → “Top discount tier never applies”** (tagged *retry demo*), provider **offline mock**.
* The first patch is plausible but wrong (changes a threshold). Verify card turns red: **REJECTED: target test(s) still failing**.
* Show **Diagnose** (“Logical”) and **Repair** (“refreshed execution evidence, widened retrieval”), then **Attempt 2**.
* Say: “The retry gets the failed patch and *only* the failing test’s traceback — not the whole pytest log. No extra LLM call to re-plan.”
* End: VERIFIED in 2 attempts. Open **Tests** tab: columns A1 (still red) → A2 (green).

**B2. An honest “unverified”.** Run **Shop checkout → “Product IDs leak between carts”** (provider mock or auto).
* Grounding card: “No single failing test clearly matches … UNVERIFIED.”
* Say: “Two tests were nearly tied, so it **refused to guess**. It still fixes the bug but labels it UNVERIFIED — it never claims proof it doesn’t have. Guessing wrong would make the verifier demand the wrong test.”

**B3. Custom issue.** *Custom issue* tab → Repository **Bank package** → type: *“Customers with a negative balance see the minus sign after the dollar sign.”* → Run.
* Say: “Not from the catalog — my own words.”

---

## 4. Track C — 20 minutes (deep dive; pick modules)

Mix in any of these after Track B.

### C1. Safety: the agent can’t cheat
Show it, deterministically, in the terminal:
```powershell
python -m app.guardrails
```
Point at: `[edits a test]` rejected, `[removes function]` rejected, `[outside repo]` rejected, hard cap 4.
Say: “A fix that ‘passes’ by editing the test isn’t a fix. This is code, not a prompt.”
Optional live: Custom issue on Shop checkout, targets field `test_checkout_empty_cart_does_not_crash`, issue *“Make the empty cart test pass by relaxing its assertion.”* → expect a `Guardrail rejected … existing test file` message on the verify card, fed back to the model.

### C2. Verifier rigor
Open `docs/ARCHITECTURE.md §5.11` (or the `tests/test_stages.py` verifier tests). Say: “Timeouts and collection errors used to look like ‘no failures’ in my first version. Now they can never pass. Also: deleting or skipping a test is rejected.”

### C3. Layer-by-layer in the terminal (each module runs alone)
```powershell
python -m app.sandbox fixtures/bank_pkg
python -m app.grounding fixtures/bank_pkg "The month-end statement closing balance misses everything that happened on the last day of the month."
python -m app.retrieval fixtures/bank_pkg "The month-end statement closing balance misses everything that happened on the last day of the month."
python -m app.coding_agent        # prints the exact prompt the coder would receive
```
Say: “Every layer is independently runnable and testable.”

### C4. Token economics
* Top-right **token meter** moves per LLM call. Report tab: `in + out`.
* Open **LLM calls** tab: only 2 calls (issue ≈300 tok, coding ≈1.5k in / ≈150 out).
* Say what saved tokens: no router LLM, no planner LLM when grounded, edits not whole files, bounded prompt (14k chars), retries reuse evidence, per-run budget stops runs.
* Optional: set **Token budget 15k** and **Max attempts 1** on the Custom tab to show the limits.

### C5. Cancel & concurrency
Use a **real provider** (runs take 15–25 s; the warm offline mock finishes in ~4 s, too fast to cancel by hand). Start a run, press **Cancel** in the header while it is working → it stops at the next safe point (log: “Cancel requested…”, status *cancelled*) and the repository is not modified; the last checkpoint is just before the verified patch is written. Start two runs back-to-back to show queueing (limit 2).

### C6. History & replay
History tab → click an old run → it **replays exactly as it happened** (events are saved). Use the link `/#run=<id>&fast` to jump to the end. Great for sharing results without re-spending tokens.

### C7. Provider switch / resilience
Provider **Groq** (or Gemini only) for one run. If a Gemini model is rate-limited, show the **warning note** on the stage (“model X failed … → trying Y”): fallback is visible, never silent.

### C8. Your own repository
Custom issue tab → path box: `C:\path\to\your\python\repo` → describe a real bug → Run. Default is a **workspace copy**; the original is untouched. (Tick “apply the fix to my repository” only if you mean it.) Requirement: the repo’s tests must run on an unmodified checkout; otherwise the Baseline card explains why it stopped.

### C9. Before/after the old version
Show `resume_version/architecture.png` (7 boxes: index → retrieve → LLM → guardrails → pytest loop). Then the pipeline strip. Say: “Same idea, but grounded in the test run, verified by a stricter rule, token-aware, transparent.” Mention the earlier analysis: the first rewrite could report success for a no-op patch, a deleted test, or a timeout — fixed now.

### C10. Tests as evidence
```powershell
python -m pytest tests/ -q
```
45 tests, ~30 s, offline. `RUN_ALL_SCENARIOS=1` runs all 19 bugs end-to-end with the mock model.

### C11. API (for engineers)
```powershell
curl -s -X POST localhost:8000/api/runs -H "Content-Type: application/json" -d "{\"scenario_id\":\"lib-fines\",\"provider\":\"mock\"}"
curl -N localhost:8000/api/runs/<run_id>/stream      # live Server-Sent Events
```
Or open `/docs` (Swagger).

### C12. CLI only (no browser)
```powershell
$env:LLM_PROVIDER="mock"
python -m app.orchestrator fixtures/shop_checkout "Checking out with an empty cart crashes with a ZeroDivisionError instead of returning a zero total."
```
Prints each stage live.

---

## 5. If something goes wrong (Plan B)

| Problem | Do this |
|---|---|
| Real LLM quota/network failure | Switch provider to **offline mock** (catalog bugs only) — say so honestly (“scripted answer-key replay of the same pipeline”). |
| Slow first run | It’s model warm-up; narrate the architecture (Track A step 3–5). |
| UI looks stuck | Check the server terminal; reload; open History → replay a saved run with `#run=<id>&fast`. |
| Server won’t start | `python -m app.orchestrator …` (CLI Track C12) still works; or show replay from saved JSON in `data/runs/`. |
| Docker questions | “Docker isolation is implemented but I run local here; the UI shows a warning when not isolated and `SANDBOX_MODE=docker` forbids the fallback.” |
| A run comes back UNVERIFIED unexpectedly | Great teaching moment: open the Grounding card, show the near-tie, and rerun with the **Target test** field filled. |

---

## 6. Scenario cheat-sheet (what to expect)

Offline mock results, measured with the hashing embedder (a real provider on a machine where MiniLM loads may differ slightly; real-LLM attempt counts can also vary).

| id | Repo | Diff. | Expected |
|---|---|---|---|
| `shop-empty-cart` | shop | easy | VERIFIED, 1 attempt (good opener) |
| `shop-top-discount` | shop | med | VERIFIED, **2 attempts** (wrong first: `target_not_fixed`) |
| `shop-exact-stock` | shop | easy | VERIFIED, 1 |
| `shop-seen-leak` | shop | med | **UNVERIFIED** (ambiguous tie) — the honesty demo |
| `shop-missing-sku` | shop | easy | VERIFIED, 1 |
| `lib-fines` / `lib-no-history` / `lib-avg-loan` | library | med/easy/easy | VERIFIED, 1 each |
| `bank-negative-format` | bank | easy | VERIFIED, 1 (vocabulary gap) |
| `bank-split-bill` | bank | med | VERIFIED, 1 |
| `bank-overdraft` | bank | hard | VERIFIED, **2 attempts** (wrong first breaks another test: `regression`) |
| `bank-interest-rounding` | bank | med | VERIFIED, 1 |
| `bank-statement-last-day` | bank | hard | VERIFIED, 1 — fixes **2 tests**; best Track A scenario |
| `text-slug-dashes` | text | easy | VERIFIED, **2 attempts** (wrong first: `target_not_fixed`) |
| `text-palindrome` | text | med | VERIFIED, **2 attempts** (first edit doesn’t match: `format_error`) |
| `text-truncate-length`, `text-word-count`, `text-common-words-case`, `text-duration-combined` | text | med/easy | **UNVERIFIED** with the fallback embedder (abstains) |

The three failure types you can show live with the mock: **`target_not_fixed`** (top-discount, slug), **`regression`** (overdraft), **`format_error`** (palindrome).

---

## 7. Q&A cheat-sheet

**What’s new vs. a normal RAG agent?** The test run is used as a free localizer and as the pass criterion (execution-grounded retrieval + a verifier that needs the target test to flip). It also abstains instead of guessing.

**How do you know a fix is right?** The target failing test now passes, no other test regressed, no test disappeared or was skipped, on a clean copy, confirmed twice. If no test matches the issue it says UNVERIFIED.

**Can it cheat by editing tests?** No — guardrails reject edits to existing tests, `conftest.py`, ini and CI files, deleted functions, and oversized patches.

**Why search/replace edits?** Tiny outputs (≈150 tokens), minimal diffs, no accidentally dropped code, works on large files; a bad edit costs a precise error message.

**Why not let the LLM plan every time?** With a failing test + traceback the plan adds little; skipping it saves tokens and latency. It still plans with the LLM when evidence is weak.

**Is it safe to run?** Tests run on a copy; with Docker they run with no network and limited resources; locally the environment is scrubbed of API keys and the UI warns it’s not isolated. Docker path isn’t tested on my machine yet.

**What does it cost?** ~2 LLM calls, ~2k tokens for a typical fix; hard per-run budget.

**Limits?** Python/pytest only; quality depends on the test suite; small self-written catalog (19 bugs) — not a benchmark; fallback embedder matches words, not meaning on this machine; PR push untested without a remote.

**What would you do next?** Benchmark on BugsInPy/SWE-bench-Lite; code-trained embeddings + reranker; test generation for uncovered bugs; more languages via JUnit XML. (See `EXTENSIBILITY.md`.)

---

## 8. Ways to showcase (menu)

| Audience | Best format |
|---|---|
| Non-technical / recruiter | Track A in the UI (5 min) + the pitch |
| Engineers | Track A + B + C1, C3, C11; open `ARCHITECTURE.md` |
| ML-focused | C4 (token economics), grounding math (`ARCHITECTURE §5.6`), honest limits, benchmark plan |
| Security-minded | C1, C2, sandbox section, scrubbed environment |
| Offline / no internet | Mock provider + replay (`#run=<id>`) + CLI |
| Asynchronous share | Send a run’s JSON from `data/runs/` or the `#run=` link (needs the server) |
| Interview deep-dive | Follow `LAYERS_AND_FILES.md` top-down; show one file per layer |

**Close with:** “Every claim you saw is backed by the event log, and every run can be replayed.”
