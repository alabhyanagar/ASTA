"""Tests for versioned asta.toml parsing and CLI integration."""

import pytest
from click.testing import CliRunner

from asta.cli import cli
from asta.configuration import ProjectConfigurationError, load_project_configuration
from asta.models import Project, ProjectConfig
from asta.schema import can_run_with_config, validate_config


def write_config(project, *, types='["unit", "integration"]', timeout=180, source="."):
    path = project / "asta.toml"
    path.write_text(
        f'''schema_version = 1

[project]
name = "configured-smoke"
source = "{source}"

[scope]
types = {types}
risk_approval = "medium"

[execution]
timeout_seconds = {timeout}
max_workers = 1
''',
        encoding="utf-8",
    )
    return path


def test_loads_and_normalizes_valid_toml(tmp_path):
    project = tmp_path / "target"
    project.mkdir()
    config_path = write_config(project)

    config = load_project_configuration(project)

    assert config["schema_version"] == 1
    assert config["scope"]["types"] == ["unit", "integration"]
    assert validate_config(config_path) == []
    assert can_run_with_config(config_path)


def test_invalid_toml_is_rejected(tmp_path):
    config_path = tmp_path / "asta.toml"
    config_path.write_text("schema_version = [", encoding="utf-8")

    errors = validate_config(config_path)

    assert errors and "Invalid TOML" in errors[0]
    assert not can_run_with_config(config_path)


def test_config_enforces_timeout_safety_limit(tmp_path):
    project = tmp_path / "target"
    project.mkdir()
    config_path = write_config(project, timeout=301)

    errors = validate_config(config_path)

    assert any("timeout_seconds" in error for error in errors)


def test_config_source_must_match_supplied_project(tmp_path):
    project = tmp_path / "target"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    write_config(project, source="../other")

    with pytest.raises(ProjectConfigurationError, match="different directory"):
        load_project_configuration(project)


def test_project_add_uses_config_and_cli_flags_override_config(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project_path = tmp_path / "target"
    project_path.mkdir()
    (project_path / "pyproject.toml").write_text('[project]\nname = "target"\nversion = "0.1.0"\n\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8")
    unit_tests = project_path / "tests"
    integration_tests = unit_tests / "integration"
    integration_tests.mkdir(parents=True)
    (unit_tests / "test_unit.py").write_text("def test_unit():\n    assert True\n", encoding="utf-8")
    (integration_tests / "test_integration.py").write_text("def test_integration():\n    assert True\n", encoding="utf-8")
    write_config(project_path)
    monkeypatch.chdir(workspace)

    runner = CliRunner()
    result = runner.invoke(cli, ["project", "add", str(project_path)], input="y\n")

    assert result.exit_code == 0, result.output
    project = Project.load(str(project_path.resolve()), workspace)
    assert project is not None
    assert project.name == "configured-smoke"
    assert project.scope.types == ["unit", "integration"]
    assert project.scope.risk_approval == "medium"
    assert project.config == ProjectConfig(timeout_seconds=180, max_workers=1)

    plan_result = runner.invoke(cli, ["plan", str(project_path)])
    assert plan_result.exit_code == 0, plan_result.output
    assert "Scope Types: unit, integration" in plan_result.output
    assert "Python Unit Testing (pytest)" in plan_result.output
    assert "Python Integration Testing (pytest)" in plan_result.output

    from asta.audit import AuditEventType, AuditLogger
    audit = AuditLogger(workspace / ".asta" / "asta.db")
    events = audit.query_events(limit=20)
    event_types = {event["event_type"] for event in events}
    assert AuditEventType.TARGET_AUTHORIZED.value in event_types
    assert AuditEventType.PLAN_REVISION_CREATED.value in event_types

    override_workspace = tmp_path / "override-workspace"
    override_workspace.mkdir()
    monkeypatch.chdir(override_workspace)
    override = runner.invoke(
        cli,
        ["project", "add", str(project_path), "--types", "unit", "--risk-approval", "low"],
        input="y\n",
    )
    assert override.exit_code == 0, override.output
    overridden = Project.load(str(project_path.resolve()), override_workspace)
    assert overridden is not None
    assert overridden.scope.types == ["unit"]
    assert overridden.scope.risk_approval == "low"


def test_invalid_config_creates_no_workspace_state_or_prompts_authorization(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project_path = tmp_path / "target"
    project_path.mkdir()
    (project_path / "asta.toml").write_text("not valid = [toml", encoding="utf-8")
    monkeypatch.chdir(workspace)

    result = CliRunner().invoke(cli, ["project", "add", str(project_path)], input="y\n")

    assert result.exit_code != 0
    assert "Invalid TOML" in result.output
    assert not (workspace / ".asta").exists()
    assert "Do you confirm ownership/authorization?" not in result.output


def test_declined_authorization_creates_no_workspace_state(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    project_path = tmp_path / "target"
    project_path.mkdir()
    monkeypatch.chdir(workspace)

    result = CliRunner().invoke(cli, ["project", "add", str(project_path)], input="n\n")

    assert result.exit_code != 0
    assert "Project ownership not confirmed" in result.output
    assert not (workspace / ".asta").exists()
    assert not (project_path / ".asta").exists()
