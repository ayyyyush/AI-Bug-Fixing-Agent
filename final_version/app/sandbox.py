"""Sandbox execution.

Every test run happens on a disposable COPY of the repo, never the caller's
real one. The real repo is only written once, by the orchestrator's promote
step, after a patch has been verified.

Modes (env SANDBOX_MODE, default "auto"):
  docker -- container only; if Docker isn't reachable the run is reported as an
            infrastructure error (never silently downgraded)
  local  -- subprocess on the host, with API keys scrubbed from its environment
  auto   -- Docker when reachable, else local with a loud warning event

Docker mode builds ONE cached image per requirements.txt hash (pytest + deps
baked in), then bind-mounts the staged copy and runs with the network disabled,
dropped capabilities, and memory/CPU/pid limits.

Results come from pytest's JUnit XML (app/testresults.py): a collection error
or timeout can never masquerade as a pass.

Runnable standalone:
    python -m app.sandbox <repo_path>
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Dict, List, Optional

from app import events, guardrails, testresults
from app.models import Diff, TestResult

IGNORED_DIR_NAMES = {
    "__pycache__", ".git", "chroma_store", "data", ".pytest_cache", ".venv", "venv", "node_modules", ".mypy_cache",
}
IGNORED_FILE_NAMES = {".env", ".sandbox_pytest.ini", ".sandbox_junit.xml"}
DEFAULT_SANDBOX_TIMEOUT_SECONDS = 120
SECRET_ENV_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|API)", re.IGNORECASE)
SANDBOX_INI = "[pytest]\njunit_family = xunit2\npythonpath = .\naddopts = -p no:cacheprovider\n"
_LINE_RE = re.compile(r"(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b")
MAX_TEST_LINES_EMITTED = 300


def sandbox_mode() -> str:
    mode = os.getenv("SANDBOX_MODE", "auto").lower()
    return mode if mode in ("auto", "docker", "local") else "auto"


def docker_available() -> bool:
    try:
        import docker

        client = docker.from_env()
        client.ping()
        return True
    except Exception:
        return False


def stage_repo(repo_path: str, run_id: str, iteration: int) -> str:
    def _ignore(_dir: str, names):
        return {n for n in names if n in IGNORED_DIR_NAMES or n in IGNORED_FILE_NAMES}

    workdir = tempfile.mkdtemp(prefix=f"finalver_{run_id}_iter{iteration}_")
    shutil.rmtree(workdir)  # copytree requires the destination not to exist
    shutil.copytree(repo_path, workdir, ignore=_ignore)
    return workdir


def remap_diff(diff: Diff, src_root: str, dst_root: str) -> Diff:
    remapped = {}
    for path, code in diff.files_changed.items():
        rel = os.path.relpath(path, src_root)
        remapped[os.path.join(dst_root, rel)] = code
    return Diff(files_changed=remapped, unified_diff=diff.unified_diff, summary=diff.summary, edits=diff.edits)


def _clean_env() -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV_RE.search(k)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _pytest_cmd(python: str, ini: str, xml: str) -> List[str]:
    return [python, "-m", "pytest", "-c", ini, "--rootdir", ".", "-v", "--tb=short", f"--junitxml={xml}", "."]


def _emit_test_line(line: str, counter: List[int]) -> None:
    if counter[0] >= MAX_TEST_LINES_EMITTED:
        return
    if "::" in line and _LINE_RE.search(line):
        counter[0] += 1
        events.emit("test.line", message=line.strip()[:200])


def _finalize(workdir: str, output: str, exit_code: Optional[int], timed_out: bool, start: float, sandbox: str) -> TestResult:
    xml_path = os.path.join(workdir, ".sandbox_junit.xml")
    parsed = testresults.parse_junit(xml_path)
    outcomes, failures = parsed if parsed else ({}, {})

    if timed_out:
        status = "timeout"
    elif exit_code in (0, 1) and parsed is not None and outcomes:
        status = "ok"
    else:
        status = "infra_error"  # collection interrupted before any test ran, crash, bad usage, no tests...
    return TestResult(
        passed=(status == "ok" and exit_code == 0),
        output=output,
        ran_in_sandbox=(sandbox == "docker"),
        duration_seconds=time.monotonic() - start,
        exit_code=exit_code,
        test_outcomes=outcomes,
        failure_text=failures,
        workdir=workdir,
        status=status,
        sandbox=sandbox,
    )


def _run_local(workdir: str, timeout: int) -> TestResult:
    start = time.monotonic()
    ini = os.path.join(workdir, ".sandbox_pytest.ini")
    with open(ini, "w", encoding="utf-8") as f:
        f.write(SANDBOX_INI)
    cmd = _pytest_cmd(sys.executable, ini, os.path.join(workdir, ".sandbox_junit.xml"))
    proc = subprocess.Popen(
        cmd, cwd=workdir, env=_clean_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", shell=False,
    )
    lines: List[str] = []
    counter = [0]
    ch = events.current()

    def reader():
        for line in proc.stdout:  # type: ignore[union-attr]
            lines.append(line)
            if ch is not None:
                with events.use_channel(ch):
                    _emit_test_line(line, counter)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        proc.wait()
    t.join(timeout=5)
    try:
        proc.stdout.close()  # type: ignore[union-attr]
    except Exception:
        pass
    output = "".join(lines)
    if timed_out:
        output += f"\n[sandbox] test run exceeded {timeout}s and was killed.\n"
    return _finalize(workdir, output, None if timed_out else proc.returncode, timed_out, start, "local")


def _docker_image(client, workdir: str) -> str:
    req_path = os.path.join(workdir, "requirements.txt")
    req = open(req_path, "rb").read() if os.path.isfile(req_path) else b""
    tag = "final-version-sandbox:" + hashlib.sha256(req).hexdigest()[:12]
    try:
        client.images.get(tag)
        return tag
    except Exception:
        pass
    events.log(f"Building cached sandbox image {tag} (one-time per requirements.txt)", stage="verify")
    ctx = tempfile.mkdtemp(prefix="sandbox_ctx_")
    try:
        with open(os.path.join(ctx, "requirements.txt"), "wb") as f:
            f.write(req)
        with open(os.path.join(ctx, "Dockerfile"), "w", encoding="utf-8") as f:
            f.write(
                "FROM python:3.12-slim\nWORKDIR /repo\nCOPY requirements.txt /tmp/requirements.txt\n"
                "RUN pip install --no-cache-dir pytest && pip install --no-cache-dir -r /tmp/requirements.txt\n"
            )
        client.images.build(path=ctx, tag=tag, rm=True, forcerm=True)
    finally:
        shutil.rmtree(ctx, ignore_errors=True)
    return tag


def _run_docker(workdir: str, timeout: int) -> TestResult:
    import docker

    start = time.monotonic()
    client = docker.from_env()
    try:
        image = _docker_image(client, workdir)
    except Exception as e:
        return TestResult(
            passed=False, output=f"Docker image build failed: {e}", ran_in_sandbox=True, workdir=workdir,
            status="infra_error", sandbox="docker",
        )
    with open(os.path.join(workdir, ".sandbox_pytest.ini"), "w", encoding="utf-8") as f:
        f.write(SANDBOX_INI)
    cmd = _pytest_cmd("python", "/repo/.sandbox_pytest.ini", "/repo/.sandbox_junit.xml")
    container = None
    timed_out = False
    exit_code: Optional[int] = None
    logs = ""
    try:
        container = client.containers.run(
            image, command=cmd, detach=True, working_dir="/repo",
            volumes={workdir: {"bind": "/repo", "mode": "rw"}},
            network_disabled=True, mem_limit="512m", nano_cpus=1_000_000_000, pids_limit=256,
            cap_drop=["ALL"], security_opt=["no-new-privileges"],
            environment={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        try:
            exit_code = container.wait(timeout=timeout).get("StatusCode", 1)
        except Exception:
            timed_out = True
        logs = container.logs().decode("utf-8", errors="replace")
        counter = [0]
        for line in logs.splitlines():
            _emit_test_line(line, counter)
    finally:
        if container is not None:
            for fn in (container.kill, lambda: container.remove(force=True)):
                try:
                    fn()
                except Exception:
                    pass
    if timed_out:
        logs += f"\n[sandbox] container exceeded {timeout}s and was killed.\n"
    return _finalize(workdir, logs, exit_code, timed_out, start, "docker")


def _execute(workdir: str, timeout: int) -> TestResult:
    mode = sandbox_mode()
    use_docker = mode in ("auto", "docker") and docker_available()
    if mode == "docker" and not use_docker:
        return TestResult(
            passed=False, output="SANDBOX_MODE=docker but no Docker daemon is reachable.", ran_in_sandbox=False,
            workdir=workdir, status="infra_error", sandbox="docker",
        )
    if use_docker:
        return _run_docker(workdir, timeout)
    if mode == "auto":
        events.log(
            "Docker is not reachable -- running tests in a LOCAL subprocess. This is NOT an isolated sandbox "
            "(API keys are scrubbed from the environment, but LLM-written code runs on this machine). "
            "Set SANDBOX_MODE=docker to forbid this.",
            level="warn", stage="verify",
        )
    return _run_local(workdir, timeout)


def run_baseline(repo_path: str, run_id: str, timeout: int = DEFAULT_SANDBOX_TIMEOUT_SECONDS) -> TestResult:
    """Run the suite on an unmodified copy of repo_path (before any patch)."""
    workdir = stage_repo(repo_path, run_id, iteration=0)
    return _execute(workdir, timeout)


def run_in_sandbox(
    repo_path: str, diff: Diff, run_id: str = "run", iteration: int = 1, timeout: int = DEFAULT_SANDBOX_TIMEOUT_SECONDS
) -> TestResult:
    """Stage a fresh copy, guardrail-validate + apply the diff inside it, run the suite."""
    repo_path = os.path.abspath(repo_path)
    workdir = stage_repo(repo_path, run_id, iteration)

    staged = remap_diff(diff, repo_path, workdir)
    ok, msg = guardrails.validate_and_write_diff(staged, workdir)
    if not ok:
        events.log(msg, level="error", stage="verify")
        return TestResult(passed=False, output=msg, ran_in_sandbox=False, workdir=workdir, status="rejected")
    return _execute(workdir, timeout)


def cleanup_workdir(workdir: Optional[str]) -> None:
    if workdir and os.path.isdir(workdir):
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    repo = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fixtures", "shop_checkout")
    print(f"mode={sandbox_mode()}  docker available: {docker_available()}")
    result = run_baseline(repo, run_id="cli-demo")
    failing = [k for k, v in result.test_outcomes.items() if v in ("FAILED", "ERROR")]
    print(f"status={result.status} exit={result.exit_code} duration={result.duration_seconds:.2f}s sandbox={result.sandbox}")
    print(f"{len(result.test_outcomes)} tests, failing: {failing}")
    cleanup_workdir(result.workdir)
