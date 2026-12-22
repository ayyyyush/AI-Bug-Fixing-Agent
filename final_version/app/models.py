"""Shared data models for the pipeline.

Every inter-stage contract is an explicit dataclass. Compared with the first
final_version these gained the fields needed for the verifier (target tests,
fixed/lost tests), for execution-grounded retrieval (evidence) and for the
live UI (per-attempt records).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class IssueSpec:
    """Stage 1 output."""

    raw_text: str
    problem_statement: str
    expected_behavior: str
    observed_behavior: str
    constraints: List[str] = field(default_factory=list)
    acceptance_criteria: List[str] = field(default_factory=list)
    issue_type: str = "unknown"  # stack_trace | behavioral | refactor | unknown

    def slug(self, max_words: int = 6) -> str:
        basis = self.problem_statement or self.raw_text
        words = "".join(c.lower() if c.isalnum() else " " for c in basis).split()
        return "-".join(words[:max_words]) or "issue"

    def query_text(self) -> str:
        return f"{self.problem_statement} {self.observed_behavior}".strip() or self.raw_text


@dataclass
class SymbolInfo:
    name: str
    kind: str  # "function" | "async_function" | "class"
    file_path: str
    start_line: int
    end_line: int
    code: str
    qualname: str = ""  # Class.method for methods, else == name


@dataclass
class FileInfo:
    path: str
    language: str
    is_test: bool
    symbols: List[SymbolInfo] = field(default_factory=list)
    imports: List[str] = field(default_factory=list)


@dataclass
class RepoMap:
    repo_path: str
    languages: Dict[str, int]
    build_system: Optional[str]
    dependency_manifest: Optional[str]
    files: List[FileInfo] = field(default_factory=list)
    test_files: List[str] = field(default_factory=list)
    entry_points: List[str] = field(default_factory=list)
    generated_at: float = field(default_factory=time.time)

    def file_info(self, path: str) -> Optional[FileInfo]:
        for f in self.files:
            if f.path == path:
                return f
        return None

    def all_symbols(self) -> List[SymbolInfo]:
        return [s for f in self.files for s in f.symbols]


@dataclass
class CodeChunk:
    """One retrieved unit of code, tagged with which retriever(s) surfaced it."""

    file_path: str
    symbol_name: str
    symbol_type: str
    code: str
    start_line: int
    end_line: int
    score: float = 0.0
    sources: List[str] = field(default_factory=list)
    role: str = "source"  # "source" | "test"
    reason: str = ""  # human-readable why (shown in the UI)
    ranks: Dict[str, int] = field(default_factory=dict)  # retriever -> 1-based rank


@dataclass
class Evidence:
    """Execution-grounded evidence derived from the baseline test run (no LLM)."""

    targets: List[str] = field(default_factory=list)  # failing test ids the issue is about
    confidence: float = 0.0
    selection_scores: Dict[str, float] = field(default_factory=dict)
    suspects: List[Dict[str, Any]] = field(default_factory=list)  # {file, symbol, why}
    error_line: str = ""
    digest: str = ""  # compact traceback digest of the target tests
    user_supplied: bool = False
    ambiguous: List[str] = field(default_factory=list)  # near-tied candidates we refused to guess between

    @property
    def strong(self) -> bool:
        return bool(self.targets) and bool(self.suspects)


@dataclass
class RankedContext:
    """Stage 4 output."""

    chunks: List[CodeChunk]
    file_contents: Dict[str, str]  # abs path -> FULL current text (diff base)
    retrievers_used: List[str]
    query: str
    repo_root: str = ""
    views: Dict[str, str] = field(default_factory=dict)  # abs path -> text shown to the LLM
    read_only: List[str] = field(default_factory=list)  # abs paths shown as read-only context
    evidence: Optional[Evidence] = None
    prompt_chars: int = 0


@dataclass
class RepairPlan:
    root_cause_hypothesis: str
    steps: List[str]
    test_strategy: str
    confidence: float
    needs_retrieval_retry: bool = False
    rewritten_query: Optional[str] = None
    source: str = "llm"  # "llm" | "grounded" (built from execution evidence, zero tokens)


@dataclass
class Diff:
    """files_changed maps absolute path -> full new file content."""

    files_changed: Dict[str, str]
    unified_diff: str
    summary: str
    edits: int = 0


@dataclass
class TestResult:
    passed: bool
    output: str
    ran_in_sandbox: bool
    duration_seconds: float = 0.0
    exit_code: Optional[int] = None
    test_outcomes: Dict[str, str] = field(default_factory=dict)  # id -> PASSED|FAILED|ERROR|SKIPPED
    failure_text: Dict[str, str] = field(default_factory=dict)  # id -> traceback text
    workdir: Optional[str] = None
    # ok | timeout | infra_error | rejected (guardrails blocked the diff before running)
    status: str = "ok"
    sandbox: str = "local"  # local | docker


@dataclass
class FailureInfo:
    category: str  # Format | Compilation | Environment | Timeout | Regression | TestTampering | Runtime | Logical | Unverified
    failing_tests: List[str]
    error_type: Optional[str]
    offending_symbol: Optional[str]
    detail: str
    classified_by: str = "rules"
    suspects: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class RegressionResult:
    """Verifier verdict for one sandbox run."""

    passed: bool
    baseline_failures: List[str]
    new_failures: List[str]
    still_failing_preexisting: List[str]
    output: str
    verified: bool = False  # True only when target tests were identified AND now pass
    reason: str = ""
    fixed_tests: List[str] = field(default_factory=list)
    lost_tests: List[str] = field(default_factory=list)
    targets: List[str] = field(default_factory=list)
    targets_unfixed: List[str] = field(default_factory=list)
    run_status: str = "ok"


@dataclass
class GitResult:
    branch: Optional[str] = None
    committed: bool = False
    commit_sha: Optional[str] = None
    pr_url: Optional[str] = None
    pr_opened: bool = False
    pushed: bool = False
    message: str = "Git integration not attempted."


@dataclass
class IterationLog:
    iteration: int
    stage: str
    detail: Dict[str, Any] = field(default_factory=dict)


@dataclass
class RunReport:
    run_id: str
    repo_path: str
    issue_text: str
    status: str  # "success" | "failed"
    iterations: int
    max_iterations: int
    final_diff: Optional[Diff]
    test_result: Optional[TestResult]
    regression_result: Optional[RegressionResult]
    git_result: Optional[GitResult]
    summary: str
    elapsed_seconds: float
    token_usage: Dict[str, int]
    run_log: List[IterationLog]
    report_path: Optional[str] = None
    # --- new in the live-pipeline version
    verdict: str = "failed"  # verified | unverified | failed
    failure_reason: Optional[str] = None
    targets: List[str] = field(default_factory=list)
    attempts: List[Dict[str, Any]] = field(default_factory=list)
    mode: str = "in_place"
    source_repo: Optional[str] = None
    scenario_id: Optional[str] = None
    token_budget: int = 0
    sandbox: str = "local"
    provider: str = "auto"
    events: List[Dict[str, Any]] = field(default_factory=list)
