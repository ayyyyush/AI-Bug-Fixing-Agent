"""GIT INTEGRATION.

Fixes vs the first version:
  * only the files the patch changed are staged (`git add -- <files>`); the old
    `git add -A` also committed any unrelated user changes and untracked files;
  * the branch is PUSHED before a PR is attempted (GitHub rejects a PR whose
    head branch isn't on the remote -- the old code never pushed, so the PR
    step could never succeed). The token is passed on the command line for the
    one push and never stored in the repo config;
  * every outcome is returned in GitResult.message and shown in the UI.

If repo_path isn't a git repository, integration is skipped (reported, not an
error). The repo is left checked out on the fix branch so the change is visible.

Runnable standalone:
    python -m app.git_integration
"""

import json
import os
import re
import urllib.error
import urllib.request
from typing import List, Optional, Tuple

from app.models import Diff, GitResult, IssueSpec


def _get_repo(repo_path: str):
    try:
        import git

        return git.Repo(repo_path)
    except Exception:
        return None


def create_branch(repo_path: str, branch_name: str) -> Optional[str]:
    repo = _get_repo(repo_path)
    if repo is None:
        return None
    if branch_name in [h.name for h in repo.heads]:
        repo.git.checkout(branch_name)
    else:
        repo.git.checkout("-b", branch_name)
    return branch_name


def commit_patch(repo_path: str, diff: Diff, message: str) -> Optional[str]:
    repo = _get_repo(repo_path)
    if repo is None:
        return None
    rels = [os.path.relpath(p, repo.working_tree_dir) for p in diff.files_changed]
    repo.git.add("--", *rels)
    if not repo.index.diff("HEAD"):
        return None  # nothing staged -- the diff already matched HEAD
    return repo.index.commit(message).hexsha


def _parse_github_remote(url: str) -> Optional[Tuple[str, str]]:
    match = re.search(r"github\.com[:/]([^/]+)/([^/.]+?)(\.git)?/?$", url.strip())
    return (match.group(1), match.group(2)) if match else None


def _push(repo, owner: str, name: str, branch: str, token: str) -> Tuple[bool, str]:
    url = f"https://x-access-token:{token}@github.com/{owner}/{name}.git"
    try:
        repo.git.push(url, f"{branch}:{branch}")
        return True, "pushed"
    except Exception as e:  # never echo the token-bearing URL
        return False, str(e).replace(token, "***")[:200]


def _open_pr(owner: str, repo_name: str, head: str, base: str, title: str, body: str, token: str) -> Optional[str]:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{owner}/{repo_name}/pulls",
        data=json.dumps({"title": title, "head": head, "base": base, "body": body}).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "Content-Type": "application/json", "User-Agent": "adaptive-repo-agent",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8")).get("html_url")
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
        return None


def generate_pr(repo_path: str, diff: Diff, issue_spec: IssueSpec, summary: str, verified: bool = True) -> GitResult:
    repo = _get_repo(repo_path)
    if repo is None:
        return GitResult(message=f"'{os.path.basename(repo_path)}' is not a git repository -- git integration skipped.")

    try:
        base_branch = repo.active_branch.name
    except (TypeError, ValueError):
        base_branch = "main"

    branch_name = f"fix/{issue_spec.slug()}"
    try:
        create_branch(repo_path, branch_name)
    except Exception as e:
        return GitResult(message=f"Could not create branch '{branch_name}': {e}")

    flag = "" if verified else " [unverified: no target test]"
    message = f"fix: {issue_spec.problem_statement or issue_spec.raw_text[:72]}{flag}\n\n{summary}"
    try:
        sha = commit_patch(repo_path, diff, message)
    except Exception as e:
        return GitResult(branch=branch_name, message=f"Could not commit patch: {e}")
    if sha is None:
        return GitResult(branch=branch_name, committed=False, message="Nothing to commit (working tree already matched).")

    token = os.getenv("GIT_HOST_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token:
        return GitResult(
            branch=branch_name, committed=True, commit_sha=sha,
            message=f"Committed {sha[:7]} on branch {branch_name}. No GIT_HOST_TOKEN/GITHUB_TOKEN set -- not pushed, no PR.",
        )
    try:
        origin_url = repo.remotes.origin.url
    except (AttributeError, ValueError):
        origin_url = None
    parsed = _parse_github_remote(origin_url) if origin_url else None
    if not parsed:
        return GitResult(
            branch=branch_name, committed=True, commit_sha=sha,
            message=f"Committed {sha[:7]}. No GitHub 'origin' remote -- not pushed, no PR.",
        )

    owner, repo_name = parsed
    pushed, push_msg = _push(repo, owner, repo_name, branch_name, token)
    if not pushed:
        return GitResult(
            branch=branch_name, committed=True, commit_sha=sha,
            message=f"Committed {sha[:7]} locally; push failed ({push_msg}) -- no PR.",
        )
    body = f"Automated fix for: {issue_spec.problem_statement}\n\n{summary}\n\n---\nOpened by the Adaptive Repo-Aware AI Agent."
    pr_url = _open_pr(owner, repo_name, branch_name, base_branch, f"Fix: {issue_spec.problem_statement or branch_name}", body, token)
    if pr_url:
        return GitResult(branch=branch_name, committed=True, commit_sha=sha, pushed=True, pr_url=pr_url, pr_opened=True, message="Pushed and PR opened.")
    return GitResult(
        branch=branch_name, committed=True, commit_sha=sha, pushed=True,
        message=f"Committed {sha[:7]} and pushed, but PR creation failed or was rejected.",
    )


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        print(generate_pr(tmp, Diff({}, "", "demo"), IssueSpec("demo", "demo issue", "", ""), "demo"))
