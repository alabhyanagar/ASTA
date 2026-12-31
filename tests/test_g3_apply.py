"""G3 step 5: approved write-back apply (branch) + PR, temp git repos."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.codegen.apply import ApplyError, apply_codegen_bundle
from asta.codegen.storage import load_codegen, save_codegen
from asta.integrations.git_pr import create_pull_request
from asta.models import Project
from tests.test_g3_cli import _seeded


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def _repo(tmp_path: Path, monkeypatch) -> Path:  # type: ignore[no-untyped-def]
    proj = _seeded(tmp_path, monkeypatch)
    _git(proj, "init", "-b", "main")
    _git(proj, "config", "user.email", "test@example.com")
    _git(proj, "config", "user.name", "ASTA Test")
    _git(proj, "add", "-A")
    _git(proj, "commit", "-m", "baseline")
    runner = CliRunner()
    assert runner.invoke(cli, ["codegen", str(proj), "--no-ai"]).exit_code == 0
    return proj


def test_apply_creates_branch_restores_original_and_idempotent(
    tmp_path, monkeypatch  # type: ignore[no-untyped-def]
) -> None:
    proj = _repo(tmp_path, monkeypatch)
    runner = CliRunner()
    # No approval yet -> refusal, no branch.
    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 2 and "approve" in result.output.lower()
    assert _git(proj, "branch", "--list", "asta/*") == ""

    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0
    # Interactive decline writes nothing.
    result = runner.invoke(
        cli, ["codegen", str(proj), "--apply"], input="n\n")
    assert result.exit_code == 2 and "cancelled" in result.output
    assert _git(proj, "branch", "--list", "asta/*") == ""

    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 0, result.output
    assert "Original branch restored: main" in result.output
    assert _git(proj, "branch", "--show-current") == "main"
    branches = _git(proj, "branch", "--list", "asta/generated-tests-*")
    branch = branches.replace("*", "").strip()
    assert branch.startswith("asta/generated-tests-")
    # Generated files are on the branch only, not the working tree.
    assert not (proj / "backend").exists()
    shown = _git(
        proj, "show",
        f"{branch}:backend/tests/generated/test_asta_api_perform_calculation.py",
    )
    assert "test_tc_001_positive_values" in shown
    assert "division_by_zero" in shown
    log = _git(proj, "log", "-1", "--format=%B", branch)
    assert "TC-001" in log and "content hash" in log
    assert _git(proj, "status", "--porcelain") == ""

    project = Project.load(str(proj), tmp_path)
    bundle = load_codegen(tmp_path, project.id)  # type: ignore[union-attr]
    assert bundle is not None
    assert bundle.applied_branch == branch and bundle.applied_commit
    assert all(t.status == "applied" for t in bundle.tests)

    # Idempotent re-apply: no new branch/commit.
    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 0 and "Already applied" in result.output
    assert _git(proj, "branch", "--list", "asta/*").count("asta/") == 1


def test_apply_subset_only_approved(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _repo(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve", "TC-001"]).exit_code == 0
    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 0, result.output
    branch = _git(proj, "branch", "--list", "asta/*").replace("*", "").strip()
    shown = _git(
        proj, "show",
        f"{branch}:backend/tests/generated/test_asta_api_perform_calculation.py",
    )
    assert "test_tc_001_positive_values" in shown
    assert "division_by_zero" not in shown


def test_apply_conflict_dirty_and_hash_refusals(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _repo(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0

    conflict = (
        proj / "backend/tests/generated/test_asta_api_perform_calculation.py"
    )
    conflict.parent.mkdir(parents=True)
    conflict.write_text("# mine\n")
    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 2 and "different content" in result.output
    assert _git(proj, "branch", "--list", "asta/*") == ""
    assert conflict.read_text() == "# mine\n"  # untouched

    conflict.unlink()
    project = Project.load(str(proj), tmp_path)
    bundle = load_codegen(tmp_path, project.id)  # type: ignore[union-attr]
    assert bundle is not None
    from asta.codegen.models import sha256_text

    bundle.files[0].content += "\n# tampered\n"
    bundle.files[0].hash = sha256_text(bundle.files[0].content)
    save_codegen(tmp_path, project.id, bundle)  # type: ignore[union-attr]
    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 2 and "changed since approval" in result.output
    assert _git(proj, "branch", "--list", "asta/*") == ""


def test_apply_failure_rolls_back(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _repo(tmp_path, monkeypatch)
    runner = CliRunner()
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0
    # No git identity anywhere -> commit fails mid-apply.
    _git(proj, "config", "--unset", "user.email")
    _git(proj, "config", "--unset", "user.name")
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
    monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
    monkeypatch.delenv("GIT_COMMITTER_NAME", raising=False)
    monkeypatch.delenv("GIT_COMMITTER_EMAIL", raising=False)
    result = runner.invoke(cli, ["codegen", str(proj), "--apply", "--yes"])
    assert result.exit_code == 2, result.output
    assert _git(proj, "branch", "--show-current") == "main"
    assert _git(proj, "branch", "--list", "asta/*") == ""
    assert not (proj / "backend").exists()
    assert _git(proj, "status", "--porcelain") == ""


def test_apply_pr_mocked_and_allowlist(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    proj = _repo(tmp_path, monkeypatch)
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True,
                   capture_output=True)
    _git(proj, "remote", "add", "origin", str(bare))
    _git(proj, "push", "origin", "main")
    runner = CliRunner()
    assert runner.invoke(
        cli, ["codegen", str(proj), "--approve-all"]).exit_code == 0
    project = Project.load(str(proj), tmp_path)
    assert project is not None
    monkeypatch.setenv("ASTA_TEST_PR_TOKEN", "secret-token-value")

    # Allowlist refusal happens before any branch is created.
    with pytest.raises(ApplyError, match="allowlist"):
        apply_codegen_bundle(
            tmp_path, project, yes=True, pr=True,
            pr_target="owner/repo",
            credential_ref="env:ASTA_TEST_PR_TOKEN",
        )
    assert _git(proj, "branch", "--list", "asta/*") == ""

    captured: dict = {}

    def fake_creator(**kwargs):  # type: ignore[no-untyped-def]
        captured.update(kwargs)
        return SimpleNamespace(url="https://example.test/pr/7")

    result = apply_codegen_bundle(
        tmp_path, project, yes=True, pr=True,
        pr_target="owner/repo", allow_target=True,
        credential_ref="env:ASTA_TEST_PR_TOKEN",
        pr_creator=fake_creator,
    )
    assert result.pr_url == "https://example.test/pr/7"
    assert captured["head_branch"] == result.branch
    assert captured["base_branch"] == "main"
    assert "TC-001" in captured["body"] and "weak" in captured["body"]
    assert "secret-token-value" not in captured["body"]
    # Branch really pushed to the bare remote.
    pushed = subprocess.run(
        ["git", f"--git-dir={bare}", "branch", "--list", "asta/*"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert result.branch in pushed
    bundle = load_codegen(tmp_path, project.id)
    assert bundle is not None and bundle.pr_url == "https://example.test/pr/7"
    assert os.environ["ASTA_TEST_PR_TOKEN"] not in (bundle.model_dump_json())


def test_create_pull_request_github_and_gitlab_mocked() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "github" in str(request.url) or "/repos/" in str(request.url):
            return httpx.Response(
                201, json={"number": 3, "html_url": "https://gh.test/pr/3"})
        return httpx.Response(
            201, json={"iid": 4, "web_url": "https://gl.test/mr/4"})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        gh = create_pull_request(
            provider="github", repo="owner/repo",
            head_branch="asta/generated-tests-x", base_branch="main",
            title="t", body="b", client=client, token="tok",
        )
        gl = create_pull_request(
            provider="gitlab", repo="group/proj",
            head_branch="asta/generated-tests-x", base_branch="main",
            title="t", body="b", client=client, token="tok",
        )
    assert gh.url == "https://gh.test/pr/3" and gh.number == 3
    assert gl.url == "https://gl.test/mr/4" and gl.number == 4
    assert seen[0].headers["Authorization"] == "Bearer tok"
    assert seen[1].headers["PRIVATE-TOKEN"] == "tok"
