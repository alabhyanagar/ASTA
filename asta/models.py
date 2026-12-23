#!/usr/bin/env python3
"""
ASTA M1 Data Models

Core data models for projects, runs, checks, and evidence.
All models are deterministic, serializable, and AI-off compatible.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Optional

# ==============================================================================
# Enums
# ==============================================================================


class ProjectType(StrEnum):
    PYTHON = "python"
    JAVASCRIPT = "javascript"
    TYPESCRIPT = "typescript"
    GO = "go"
    JAVA = "java"
    RUST = "rust"
    UNKNOWN = "unknown"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    PARTIAL = "partial"
    CANCELLED = "cancelled"
    NO_RESULT = "no_result"


class CheckStatus(StrEnum):
    PASSED = "Passed"
    FAILED = "Failed"
    FLAKY = "Flaky"
    SKIPPED = "Skipped"
    BLOCKED = "Blocked"
    INCONCLUSIVE = "Inconclusive"
    UNSUPPORTED = "Unsupported"
    ERROR = "Error"


# ==============================================================================
# Core Models
# ==============================================================================


@dataclass
class ProjectScope:
    """Project testing scope configuration."""

    types: list[str] = field(default_factory=list)
    risk_approval: str = "high"  # low, medium, high, critical

    def to_dict(self) -> dict:
        return {"types": self.types, "risk_approval": self.risk_approval}

    @classmethod
    def from_dict(cls, data: dict) -> "ProjectScope":
        return cls(types=data.get("types", []), risk_approval=data.get("risk_approval", "high"))


@dataclass
class ProjectConfig:
    """Project execution configuration."""

    timeout_seconds: int = 300
    max_workers: int = 1

    def __post_init__(self) -> None:
        from asta.schema import MAX_WORKERS_LIMIT

        if isinstance(self.max_workers, bool) or not isinstance(self.max_workers, int):
            raise ValueError(f"max_workers must be an integer between 1 and {MAX_WORKERS_LIMIT}")
        if self.max_workers < 1 or self.max_workers > MAX_WORKERS_LIMIT:
            raise ValueError(
                f"max_workers must be between 1 and {MAX_WORKERS_LIMIT}, got {self.max_workers}"
            )

    def to_dict(self) -> dict:
        return {"timeout_seconds": self.timeout_seconds, "max_workers": self.max_workers}

    @classmethod
    def from_dict(cls, data: dict) -> "ProjectConfig":
        return cls(
            timeout_seconds=data.get("timeout_seconds", 300),
            max_workers=data.get("max_workers", 1),
        )


@dataclass
class ProjectCredentials:
    """Project credential references (never stores actual secrets)."""

    reference: str | None = None  # e.g., "os-keyring:my-secret"

    def to_dict(self) -> dict:
        return {"reference": self.reference} if self.reference else {}

    @classmethod
    def from_dict(cls, data: dict) -> "ProjectCredentials":
        return cls(reference=data.get("reference"))


@dataclass
class ProjectDependencies:
    """Pinned project dependencies."""

    pytest: str = ">=8.2.0,<9.0.0"
    requests: str = "==2.32.3"
    schemathesis: str = ">=4.0.0"
    httpx: str = "==0.27.0"

    def to_dict(self) -> dict:
        return {
            "pytest": self.pytest,
            "requests": self.requests,
            "schemathesis": self.schemathesis,
            "httpx": self.httpx,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ProjectDependencies":
        return cls(
            pytest=data.get("pytest", ">=8.2.0,<9.0.0"),
            requests=data.get("requests", "==2.32.3"),
            schemathesis=data.get("schemathesis", ">=4.0.0"),
            httpx=data.get("httpx", "==0.27.0"),
        )


@dataclass
class ProjectProfile:
    """Detected project profile from static inspection."""

    detected_type: ProjectType = ProjectType.UNKNOWN
    language: str = "unknown"
    version: str | None = None
    frameworks: list[str] = field(default_factory=list)
    manifests: list[str] = field(default_factory=list)
    build_commands: list[str] = field(default_factory=list)
    test_commands: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    confidence: float = 0.0  # 0.0 to 1.0
    unknown: list[str] = field(default_factory=list)  # Unknown facts with reasons

    def to_dict(self) -> dict:
        return {
            "detected_type": self.detected_type.value,
            "language": self.language,
            "version": self.version,
            "frameworks": self.frameworks,
            "manifests": self.manifests,
            "build_commands": self.build_commands,
            "test_commands": self.test_commands,
            "dependencies": self.dependencies,
            "confidence": self.confidence,
            "unknown": self.unknown,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ProjectProfile":
        return cls(
            detected_type=ProjectType(data.get("detected_type", "unknown")),
            language=data.get("language", "unknown"),
            version=data.get("version"),
            frameworks=data.get("frameworks", []),
            manifests=data.get("manifests", []),
            build_commands=data.get("build_commands", []),
            test_commands=data.get("test_commands", []),
            dependencies=data.get("dependencies", []),
            confidence=data.get("confidence", 0.0),
            unknown=data.get("unknown", []),
        )


NAME_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def validate_user_label(
    value: str | None,
    *,
    kind: str = "Name",
    disallow_digits_only: bool = False,
) -> str | None:
    """Validate optional user-supplied plan/run name labels safely."""
    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{kind} cannot be empty.")
    if not NAME_SLUG_RE.match(normalized):
        raise ValueError(
            f"Invalid {kind.lower()} {value!r}. Must start with an alphanumeric character "
            "and use 1-64 characters from [A-Za-z0-9._-] (no spaces or slashes)."
        )
    if disallow_digits_only and normalized.isdigit():
        raise ValueError(
            f"{kind} {normalized!r} cannot be purely numeric; include at least one non-digit character."
        )
    return normalized


def validate_run_name_available(
    workspace_path: Path,
    project: "Project",
    run_name: str | None,
) -> str | None:
    """Validate optional run_name format and ensure it is unused within this project."""
    normalized = validate_user_label(run_name, kind="Run name", disallow_digits_only=False)
    if normalized is None:
        return None

    lowered = normalized.lower()
    runs_dir = project.get_runs_dir(workspace_path)
    if runs_dir.exists():
        for run_file in sorted(runs_dir.glob("run_*.json")):
            try:
                data = json.loads(run_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            existing_name = str(data.get("run_name") or "").strip()
            if existing_name and existing_name.lower() == lowered:
                raise ValueError(
                    f"Run name '{normalized}' already exists for project '{project.name}' "
                    f"(run_id={data.get('run_id', 'unknown')}). Choose a unique --name."
                )

    db_path = workspace_path / ".asta" / "asta.db"
    if db_path.is_file():
        import sqlite3
        from contextlib import closing

        try:
            with closing(sqlite3.connect(db_path)) as conn:
                cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(run_state_machine)").fetchall()
                }
                if "run_name" in cols:
                    row = conn.execute(
                        "SELECT run_id FROM run_state_machine WHERE project_id = ? AND LOWER(run_name) = ? LIMIT 1",
                        (project.id, lowered),
                    ).fetchone()
                    if row is not None:
                        raise ValueError(
                            f"Run name '{normalized}' already exists for project '{project.name}' "
                            f"(run_id={row[0]}). Choose a unique --name."
                        )
        except sqlite3.Error:
            pass

    return normalized


@dataclass
class Project:
    """ASTA Project - core entity for testing."""

    id: str
    name: str
    source_path: str
    created_at: str
    updated_at: str
    profile: ProjectProfile
    scope: ProjectScope
    config: ProjectConfig
    credentials: ProjectCredentials
    dependencies: ProjectDependencies
    checks_included: list[str] = field(default_factory=list)
    checks_excluded: list[str] = field(default_factory=list)
    checks_blocked: list[str] = field(default_factory=list)
    checks_unsupported: list[str] = field(default_factory=list)
    checks_awaiting_authorization: list[str] = field(default_factory=list)
    authorization_confirmed: bool = False
    ownership_confirmed: bool = False
    status: str = "active"
    archived_at: str | None = None
    intake_mode: str = "local"
    target_url: str | None = None
    selected_plan_revision: int | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "source_path": self.source_path,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "profile": self.profile.to_dict(),
            "scope": self.scope.to_dict(),
            "config": self.config.to_dict(),
            "credentials": self.credentials.to_dict(),
            "dependencies": self.dependencies.to_dict(),
            "checks_included": self.checks_included,
            "checks_excluded": self.checks_excluded,
            "checks_blocked": self.checks_blocked,
            "checks_unsupported": self.checks_unsupported,
            "checks_awaiting_authorization": self.checks_awaiting_authorization,
            "authorization_confirmed": self.authorization_confirmed,
            "ownership_confirmed": self.ownership_confirmed,
            "status": self.status,
            "archived_at": self.archived_at,
            "intake_mode": self.intake_mode,
            "target_url": self.target_url,
            "selected_plan_revision": self.selected_plan_revision,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Project":
        return cls(
            id=data["id"],
            name=data["name"],
            source_path=data["source_path"],
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            profile=ProjectProfile.from_dict(data["profile"]),
            scope=ProjectScope.from_dict(data["scope"]),
            config=ProjectConfig.from_dict(data["config"]),
            credentials=ProjectCredentials.from_dict(data.get("credentials", {})),
            dependencies=ProjectDependencies.from_dict(data.get("dependencies", {})),
            checks_included=data.get("checks_included", []),
            checks_excluded=data.get("checks_excluded", []),
            checks_blocked=data.get("checks_blocked", []),
            checks_unsupported=data.get("checks_unsupported", []),
            checks_awaiting_authorization=data.get("checks_awaiting_authorization", []),
            authorization_confirmed=data.get("authorization_confirmed", False),
            ownership_confirmed=data.get("ownership_confirmed", False),
            status=data.get("status", "active"),
            archived_at=data.get("archived_at"),
            intake_mode=data.get("intake_mode", "local"),
            target_url=data.get("target_url"),
            selected_plan_revision=data.get("selected_plan_revision"),
        )

    def save(self, workspace_path: Path) -> None:
        """Save project to workspace."""
        project_dir = workspace_path / ".asta" / "projects" / self.id
        project_dir.mkdir(parents=True, exist_ok=True)

        project_file = project_dir / "project.json"
        project_file.write_text(json.dumps(self.to_dict(), indent=2))

    @classmethod
    def load(cls, source_path: str, workspace_path: Path) -> Optional["Project"]:
        """Load project from source path."""
        projects_dir = workspace_path / ".asta" / "projects"
        if not projects_dir.exists():
            return None

        import os
        try:
            resolved_target = os.path.normcase(str(Path(source_path).resolve()))
        except (OSError, ValueError):
            resolved_target = None

        for project_dir in sorted(projects_dir.iterdir()):
            if not project_dir.is_dir():
                continue
            project_file = project_dir / "project.json"
            if project_file.exists():
                data = json.loads(project_file.read_text())
                stored_source = data.get("source_path")
                stored_target_url = data.get("target_url")

                if data.get("id") == source_path:
                    return cls.from_dict(data)

                if stored_target_url and str(source_path).strip().lower().rstrip("/") == str(stored_target_url).strip().lower().rstrip("/"):
                    return cls.from_dict(data)

                # First try resolved path comparison (handles relative vs absolute paths & Windows case)
                if resolved_target and stored_source:
                    try:
                        if os.path.normcase(str(Path(stored_source).resolve())) == resolved_target:
                            return cls.from_dict(data)
                    except (OSError, ValueError):
                        pass

                # Fallback to exact string match for exact matches
                if stored_source == source_path:
                    return cls.from_dict(data)

        return None

    @classmethod
    def create(
        cls,
        path: str,
        workspace_path: Path,
        scope_types: list[str] = None,
        risk_approval: str = "high",
        config: ProjectConfig = None,
        credentials: ProjectCredentials = None,
        dependencies: ProjectDependencies = None,
        name: str | None = None,
        black_box: bool = False,
    ) -> "Project":
        """Create a new project from a local folder or --black-box HTTP(S) target URL."""
        if black_box:
            normalized_url = normalize_black_box_url(path)
            existing = cls.load(normalized_url, workspace_path)
            if existing:
                raise ValueError(f"Project already exists: {existing.id} ({existing.name})")

            from urllib.parse import urlsplit

            parsed = urlsplit(normalized_url)
            url_hash = hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()[:12]
            project_id = f"proj_{url_hash}"
            black_box_dir = workspace_path / ".asta" / "projects" / project_id / "black_box"
            black_box_dir.mkdir(parents=True, exist_ok=True)
            resolved_host = parsed.netloc or parsed.hostname or "black-box-target"
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            profile = ProjectProfile(
                detected_type=ProjectType.UNKNOWN,
                frameworks=[],
                manifests=[],
                build_commands=[],
                test_commands=[],
                dependencies=[],
                confidence=1.0,
                unknown=["black_box_url_no_local_source"],
            )
            project = cls(
                id=project_id,
                name=name or resolved_host,
                source_path=str(black_box_dir.resolve()),
                created_at=now,
                updated_at=now,
                profile=profile,
                scope=ProjectScope(types=scope_types or [], risk_approval=risk_approval),
                config=config or ProjectConfig(),
                credentials=credentials or ProjectCredentials(),
                dependencies=dependencies or ProjectDependencies(),
                intake_mode="black_box",
                target_url=normalized_url,
            )
            project.save(workspace_path)
            return project

        unsupported = classify_intake_source(path)
        if unsupported:
            raise UnsupportedIntakeError(unsupported)
        path_obj = Path(path).resolve()

        if not path_obj.exists():
            raise ValueError(f"Source path does not exist: {path}")

        if not path_obj.is_dir():
            raise ValueError(f"Source path is not a directory: {path}")

        # Check if project already exists
        existing = cls.load(path, workspace_path)
        if existing:
            raise ValueError(f"Project already exists: {existing.id} ({existing.name})")

        # Generate project ID from path
        path_hash = hashlib.sha256(str(path_obj).encode()).hexdigest()[:12]
        project_id = f"proj_{path_hash}"

        # Detect profile
        profile = detect_project_profile(path_obj)

        # Create project
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        project = cls(
            id=project_id,
            name=name or path_obj.name or "unnamed-project",
            source_path=str(path_obj),
            created_at=now,
            updated_at=now,
            profile=profile,
            scope=ProjectScope(types=scope_types or [], risk_approval=risk_approval),
            config=config or ProjectConfig(),
            credentials=credentials or ProjectCredentials(),
            dependencies=dependencies or ProjectDependencies(),
        )

        # Save to workspace
        project.save(workspace_path)

        return project

    def get_workspace(self, workspace_path: Path) -> Path:
        """Get project workspace directory."""
        return workspace_path / ".asta" / "projects" / self.id

    def get_runs_dir(self, workspace_path: Path) -> Path:
        """Get project runs directory."""
        return self.get_workspace(workspace_path) / "runs"

    def get_approvals_dir(self, workspace_path: Path) -> Path:
        """Get project approvals directory."""
        return self.get_workspace(workspace_path) / "approvals"

    @staticmethod
    def get_runs(workspace_path: Path) -> list[dict[str, Any]]:
        """Get all runs across all projects, sorted by revision number."""
        return get_all_runs(workspace_path)

    @classmethod
    def list_all(
        cls,
        workspace_path: Path,
        status_filter: str | None = None,
    ) -> list["Project"]:
        """List persisted projects in workspace, optionally filtered by status."""
        projects_dir = workspace_path / ".asta" / "projects"
        if not projects_dir.exists():
            return []

        normalized_filter = status_filter.strip().lower() if status_filter else None
        if normalized_filter == "all":
            normalized_filter = None

        projects: list[Project] = []
        for project_dir in sorted(projects_dir.iterdir()):
            if not project_dir.is_dir():
                continue
            project_file = project_dir / "project.json"
            if not project_file.exists():
                continue
            try:
                data = json.loads(project_file.read_text(encoding="utf-8"))
                project = cls.from_dict(data)
            except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
            if normalized_filter and project.status != normalized_filter:
                continue
            projects.append(project)

        projects.sort(key=lambda p: (0 if p.status == "active" else 1, p.name.lower(), p.id))
        return projects

    def list_plans(self, workspace_path: Path) -> list["Plan"]:
        """List all persisted plan revisions for this project in ascending order."""
        from .planner import Plan

        runs_dir = self.get_runs_dir(workspace_path)
        if not runs_dir.exists():
            return []

        items: list[tuple[int, Plan]] = []
        for path in runs_dir.glob("plan_*.json"):
            suffix = path.stem.rsplit("_", 1)[-1]
            if not suffix.isdigit():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                plan = Plan.from_dict(data)
                items.append((plan.plan_revision, plan))
            except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue

        items.sort(key=lambda pair: pair[0])
        return [plan for _, plan in items]

    def get_plan(self, workspace_path: Path, selector: int | str | None = None) -> Optional["Plan"]:
        """Resolve a plan by revision number or plan_name (defaults to current plan)."""
        if selector is None:
            return self.get_current_plan(workspace_path)

        plans = self.list_plans(workspace_path)
        if not plans:
            return None

        if isinstance(selector, int) and not isinstance(selector, bool):
            for plan in plans:
                if plan.plan_revision == selector:
                    return plan
            return None

        raw = str(selector).strip()
        if not raw:
            return None

        if raw.isdigit():
            target_rev = int(raw)
            for plan in plans:
                if plan.plan_revision == target_rev:
                    return plan

        for plan in plans:
            if plan.plan_name and plan.plan_name == raw:
                return plan

        lowered = raw.lower()
        for plan in plans:
            if plan.plan_name and plan.plan_name.lower() == lowered:
                return plan

        return None

    def get_current_plan(self, workspace_path: Path) -> Optional["Plan"]:
        """Get the active selected plan (or highest revision when unselected)."""
        from .planner import Plan

        runs_dir = self.get_runs_dir(workspace_path)
        if not runs_dir.exists():
            return None

        if self.selected_plan_revision is not None:
            selected_file = runs_dir / f"plan_{self.selected_plan_revision}.json"
            if selected_file.exists():
                data = json.loads(selected_file.read_text(encoding="utf-8"))
                return Plan.from_dict(data)

        plan_files = list(runs_dir.glob("plan_*.json"))
        if not plan_files:
            return None

        def revision(path: Path) -> int:
            try:
                return int(path.stem.rsplit("_", 1)[-1])
            except ValueError:
                return -1

        latest_plan = max(plan_files, key=revision)
        data = json.loads(latest_plan.read_text(encoding="utf-8"))
        return Plan.from_dict(data)

    def select_plan(self, workspace_path: Path, selector: int | str) -> "Plan":
        """Switch active selected plan revision and sync project scope to that plan."""
        plan = self.get_plan(workspace_path, selector)
        if plan is None:
            raise ValueError(f"Plan '{selector}' not found for project '{self.name}'.")

        self.selected_plan_revision = plan.plan_revision
        self.scope.types = list(plan.scope_types)
        self.scope.risk_approval = plan.risk_approval
        self.updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        self.save(workspace_path)
        return plan


# ==============================================================================
# Profile Detection
# ==============================================================================


def detect_project_profile(path: Path) -> ProjectProfile:
    """Detect project profile from static inspection (no module execution)."""
    profile = ProjectProfile()
    confidence_scores = []

    # Check for Python project
    python_indicators = {
        "pyproject.toml": 0.9,
        "setup.py": 0.8,
        "setup.cfg": 0.7,
        "requirements.txt": 0.6,
        "Pipfile": 0.7,
        "poetry.lock": 0.8,
    }

    for indicator, weight in python_indicators.items():
        if (path / indicator).exists():
            profile.detected_type = ProjectType.PYTHON
            profile.language = "python"
            confidence_scores.append(weight)
            profile.manifests.append(indicator)

    # Check for JavaScript/TypeScript
    js_indicators = {
        "package.json": 0.9,
        "pnpm-lock.yaml": 0.7,
        "yarn.lock": 0.7,
        "tsconfig.json": 0.6,
    }

    for indicator, weight in js_indicators.items():
        if (path / indicator).exists():
            if profile.detected_type == ProjectType.UNKNOWN:
                profile.detected_type = ProjectType.JAVASCRIPT
                profile.language = "javascript"
            confidence_scores.append(weight)
            profile.manifests.append(indicator)

    # TypeScript override
    if (path / "tsconfig.json").exists():
        profile.detected_type = ProjectType.TYPESCRIPT
        profile.language = "typescript"
        confidence_scores.append(0.8)
        profile.manifests.append("tsconfig.json")

    # Go
    if (path / "go.mod").exists():
        profile.detected_type = ProjectType.GO
        profile.language = "go"
        confidence_scores.append(0.9)
        profile.manifests.append("go.mod")

    # Java
    java_indicators = {
        "pom.xml": 0.9,
        "build.gradle": 0.8,
        "build.gradle.kts": 0.8,
    }
    for indicator, weight in java_indicators.items():
        if (path / indicator).exists():
            profile.detected_type = ProjectType.JAVA
            profile.language = "java"
            confidence_scores.append(weight)
            profile.manifests.append(indicator)

    # Rust
    if (path / "Cargo.toml").exists():
        profile.detected_type = ProjectType.RUST
        profile.language = "rust"
        confidence_scores.append(0.9)
        profile.manifests.append("Cargo.toml")

    # Set confidence as max of all scores
    profile.confidence = max(confidence_scores) if confidence_scores else 0.0

    # If no clear detection, mark unknown
    if profile.detected_type == ProjectType.UNKNOWN:
        profile.unknown.append("Project type could not be determined from manifests")

    # Detect frameworks for Python
    if profile.detected_type == ProjectType.PYTHON:
        _detect_python_frameworks(path, profile)

    # Detect test commands
    _detect_test_commands(path, profile)

    return profile


def _detect_python_frameworks(path: Path, profile: ProjectProfile):
    """Detect Python frameworks from project files."""
    # Check pyproject.toml
    pyproject = path / "pyproject.toml"
    if pyproject.exists():
        content = pyproject.read_text()
        frameworks = {
            "fastapi": "FastAPI",
            "django": "Django",
            "flask": "Flask",
            "starlette": "Starlette",
            "pytest": "pytest",
        }
        for key, name in frameworks.items():
            if key in content.lower():
                profile.frameworks.append(name)

    # Check requirements.txt
    reqs = path / "requirements.txt"
    if reqs.exists():
        content = reqs.read_text()
        frameworks = {
            "fastapi": "FastAPI",
            "django": "Django",
            "flask": "Flask",
            "requests": "Requests",
            "sqlalchemy": "SQLAlchemy",
        }
        for key, name in frameworks.items():
            if key in content.lower():
                if name not in profile.frameworks:
                    profile.frameworks.append(name)


def _detect_test_commands(path: Path, profile: ProjectProfile):
    """Detect test commands from project configuration."""
    # pytest
    if (path / "pytest.ini").exists() or (path / "pyproject.toml").exists():
        profile.test_commands.append("pytest")

    # tox
    if (path / "tox.ini").exists():
        profile.test_commands.append("tox")

    # npm test
    package_json = path / "package.json"
    if package_json.exists():
        try:
            content = json.loads(package_json.read_text())
            scripts = content.get("scripts", {})
            if "test" in scripts:
                profile.test_commands.append("npm test")
        except Exception:
            pass

    # Default pytest if nothing found and Python project
    if profile.detected_type == ProjectType.PYTHON and not profile.test_commands:
        profile.test_commands.append("pytest")


# ==============================================================================
# Workspace Management
# ==============================================================================


def resolve_workspace_path() -> Path:
    """Resolve the canonical ASTA workspace path for the current directory."""
    return Path.cwd()


class Workspace:
    """ASTA workspace management."""

    def __init__(self, path: Path):
        self.path = path
        self.projects_dir = path / ".asta" / "projects"
        self.global_dir = path / ".asta"

    def initialize(self) -> None:
        """Initialize workspace directories."""
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        (self.global_dir / "config").mkdir(parents=True, exist_ok=True)
        (self.global_dir / "cache").mkdir(parents=True, exist_ok=True)

    def get_project(self, project_id: str) -> Project | None:
        """Get project by ID."""
        project_file = self.projects_dir / project_id / "project.json"
        if project_file.exists():
            data = json.loads(project_file.read_text())
            return Project.from_dict(data)
        return None

    def list_projects(self) -> list[Project]:
        """List all projects in workspace."""
        projects = []
        if self.projects_dir.exists():
            for project_dir in self.projects_dir.iterdir():
                project_file = project_dir / "project.json"
                if project_file.exists():
                    data = json.loads(project_file.read_text())
                    projects.append(Project.from_dict(data))
        return projects


# ==============================================================================
# Project Intake Validation
# ==============================================================================

ARCHIVE_EXTENSIONS = (
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
    ".zip",
    ".tar",
    ".tgz",
    ".tbz2",
    ".txz",
    ".7z",
    ".rar",
)
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
REMOTE_URL_OR_GIT_RE = re.compile(
    r"^(?:https?|ssh|git|file|ftp)://|^[A-Za-z][A-Za-z0-9+.-]+:|^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:",
    re.IGNORECASE,
)


class UnsupportedIntakeError(ValueError):
    """Raised when project intake targets an unsupported remote URL or archive."""


class ConfirmationRequiredError(ValueError):
    """Raised when required explicit confirmation was declined or omitted non-interactively."""


def normalize_black_box_url(raw_url: str) -> str:
    """Validate and normalize an HTTP(S) target URL for --black-box project intake (ADR-040)."""
    from urllib.parse import urlsplit, urlunsplit

    raw = str(raw_url or "").strip()
    if not raw:
        raise UnsupportedIntakeError("Black-box target URL cannot be empty.")
    lowered = raw.lower()
    if any(lowered.endswith(ext) for ext in ARCHIVE_EXTENSIONS):
        raise UnsupportedIntakeError(
            f"Unsupported intake source '{raw}': archive URLs/files are not valid black-box targets."
        )
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise UnsupportedIntakeError(
            f"Unsupported black-box intake target '{raw}': provide an http:// or https:// URL."
        )
    if parsed.username or parsed.password:
        raise UnsupportedIntakeError(
            "Black-box target URL must not contain embedded username/password credentials."
        )
    host = f"[{parsed.hostname.lower()}]" if ":" in parsed.hostname else parsed.hostname.lower()
    default_port = 443 if parsed.scheme == "https" else 80
    netloc = f"{host}:{parsed.port}" if parsed.port and parsed.port != default_port else host
    path = (parsed.path or "").rstrip("/")
    return urlunsplit((parsed.scheme, netloc, path, "", ""))


def classify_intake_source(path: str, *, black_box: bool = False) -> str | None:
    """Classify unsupported remote URLs, Git addresses, and archives without misclassifying Windows drives."""
    raw = str(path or "").strip()
    if not raw:
        return None

    if black_box:
        try:
            normalize_black_box_url(raw)
            return None
        except UnsupportedIntakeError as exc:
            return str(exc)

    # Windows drive paths (e.g. D:\project, D:/project) and UNC paths are local filesystem paths.
    if not WINDOWS_DRIVE_RE.match(raw) and not raw.startswith(("\\\\", "//")):
        if REMOTE_URL_OR_GIT_RE.match(raw):
            return (
                f"Unsupported intake source '{raw}': remote Git repositories and URLs "
                "('http://', 'https://', 'git@', 'ssh://', 'file://') are not supported without --black-box. "
                "Provide a local directory path or pass --black-box for an authorized HTTP(S) target URL."
            )

    candidate = Path(raw)
    if not candidate.is_dir():
        lowered = raw.rstrip("\\/").lower()
        if any(lowered.endswith(ext) for ext in ARCHIVE_EXTENSIONS):
            return (
                f"Unsupported intake source '{raw}': archive inputs "
                "(.zip, .tar, .tar.gz, .tgz, .tar.bz2, .7z, .rar) are not supported in M1. "
                "Extract the archive locally and provide the directory path."
            )
    return None


def validate_project_intake(
    path: str, workspace_path: Path | None = None, *, black_box: bool = False
) -> list[str]:
    """Validate project intake path or black-box URL. Returns list of errors (empty = valid)."""
    errors = []

    raw = str(path or "").strip()
    if not raw:
        errors.append("Project path cannot be empty.")
        return errors

    unsupported_reason = classify_intake_source(raw, black_box=black_box)
    if unsupported_reason:
        errors.append(unsupported_reason)
        return errors

    if black_box:
        return []

    path_obj = Path(raw)

    if not path_obj.exists():
        errors.append(f"Path does not exist: {path}")
        return errors

    if not path_obj.is_dir():
        errors.append(f"Path is not a directory: {path}")
        return errors

    # Check for read access
    try:
        list(path_obj.iterdir())
    except PermissionError:
        errors.append(f"No read permission for path: {path}")
        return errors

    # Workspace writes happen only after explicit ownership authorization.

    return errors


def confirm_project_ownership(path: str, *, black_box: bool = False) -> bool:
    """Prompt user to confirm project ownership/authorization."""
    import click

    if black_box:
        click.echo(f"Black-box target intake: {path}")
        click.echo("Mode: remote HTTP(S) target only (no local source directory)")
    else:
        path_obj = Path(path).resolve()
        click.echo(f"Project intake: {path_obj}")
        click.echo("Detected project type: will be determined by inspection")
    click.echo("")
    click.echo("By proceeding, you confirm:")
    click.echo("  - You own or are authorized to test this project/target")
    if not black_box:
        click.echo("  - The project source will NOT be modified during testing")
    click.echo("  - Test execution and crawling will occur in isolated containers")
    click.echo("")

    return click.confirm("Do you confirm ownership/authorization?", default=True)


# ==============================================================================
# CLI Integration
# ==============================================================================


def validate_storage_state_ref(storage_state_ref: str) -> str:
    """Validate that storage_state_ref is a credential reference (env:/os-keyring:), never raw secret JSON."""
    cleaned = storage_state_ref.strip()
    if not cleaned or not cleaned.startswith(("env:", "os-keyring:")):
        raise ValueError(
            "Invalid storage_state_ref: use 'env:NAME' or 'os-keyring:SERVICE:ACCOUNT', "
            "never raw session JSON or secrets."
        )
    if cleaned.startswith("env:") and not cleaned[4:].strip():
        raise ValueError("Invalid storage_state_ref: 'env:' requires a variable name.")
    if cleaned.startswith("os-keyring:") and ":" not in cleaned[11:]:
        raise ValueError("Invalid storage_state_ref: use 'os-keyring:SERVICE:ACCOUNT'.")
    return cleaned


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return json.dumps(str(value))


def _serialize_asta_toml(data: dict[str, Any]) -> str:
    lines: list[str] = [f"schema_version = {int(data.get('schema_version', 1))}"]
    for key, val in data.items():
        if key == "schema_version" or isinstance(val, dict):
            continue
        lines.append(f"{key} = {_toml_value(val)}")
    for section, val in data.items():
        if not isinstance(val, dict):
            continue
        lines.append("")
        lines.append(f"[{section}]")
        for sub_key, sub_val in val.items():
            if isinstance(sub_val, dict):
                lines.append("")
                lines.append(f"[{section}.{sub_key}]")
                for k2, v2 in sub_val.items():
                    lines.append(f"{k2} = {_toml_value(v2)}")
            elif isinstance(sub_val, list) and sub_val and all(isinstance(x, dict) for x in sub_val):
                for item in sub_val:
                    lines.append("")
                    lines.append(f"[[{section}.{sub_key}]]")
                    for k2, v2 in item.items():
                        lines.append(f"{k2} = {_toml_value(v2)}")
            else:
                lines.append(f"{sub_key} = {_toml_value(sub_val)}")
    lines.append("")
    return "\n".join(lines)


def save_project_storage_state_ref(project: Project, storage_state_ref: str) -> Path:
    """Persist [auth] mode='storage_state' + storage_state_ref in the project's asta.toml cleanly."""
    validated_ref = validate_storage_state_ref(storage_state_ref)
    from asta.schema import load_toml

    source_dir = Path(project.source_path)
    source_dir.mkdir(parents=True, exist_ok=True)
    toml_path = source_dir / "asta.toml"
    if toml_path.exists():
        existing, errors = load_toml(toml_path)
        if errors or existing is None:
            raise ValueError("Existing asta.toml is invalid: " + "; ".join(errors))
        data = dict(existing)
    else:
        data = {
            "schema_version": 1,
            "project": {"name": project.name, "source": "."},
            "scope": {
                "types": list(project.scope.types or ["ui"]),
                "risk_approval": project.scope.risk_approval or "high",
            },
            "execution": {
                "timeout_seconds": project.config.timeout_seconds,
                "max_workers": project.config.max_workers,
            },
        }
    auth_block = dict(data.get("auth") or {})
    auth_block["mode"] = "storage_state"
    auth_block["storage_state_ref"] = validated_ref
    data["auth"] = auth_block
    toml_path.write_text(_serialize_asta_toml(data), encoding="utf-8")
    _checked, errs = load_toml(toml_path)
    if errs:
        raise ValueError("Failed to validate written asta.toml: " + "; ".join(errs))
    return toml_path


def project_add_command(
    path: str,
    scope_types: list[str] = None,
    risk_approval: str = None,
    workspace_path: Path = None,
    confirm_ownership: bool | None = None,
    black_box: bool = False,
    storage_state_ref: str | None = None,
) -> Project:
    """Validate, authorize, and register a local project or black-box URL without modifying targets."""
    from asta.configuration import load_project_configuration
    from asta.scope import normalize_scope_types

    if workspace_path is None:
        workspace_path = resolve_workspace_path()

    # All read-only validation happens before workspace creation or authorization prompts.
    unsupported_reason = classify_intake_source(path, black_box=black_box)
    if unsupported_reason:
        raise UnsupportedIntakeError(unsupported_reason)

    errors = validate_project_intake(path, workspace_path=workspace_path, black_box=black_box)
    if errors:
        raise ValueError(
            "Project intake validation failed:\n" + "\n".join(f"  - {e}" for e in errors)
        )

    validated_storage_ref = (
        validate_storage_state_ref(storage_state_ref) if storage_state_ref is not None else None
    )

    if black_box:
        normalized_url = normalize_black_box_url(path)
        existing = Project.load(normalized_url, workspace_path)
        if existing:
            raise ValueError(f"Project already exists: {existing.id} ({existing.name})")

        selected_types = normalize_scope_types(scope_types) if scope_types else []
        selected_risk = risk_approval or "high"
        if confirm_ownership is False:
            raise ConfirmationRequiredError(
                "Target ownership/authorization confirmation is required; "
                "pass --confirm-ownership when running non-interactively."
            )
        if confirm_ownership is None and not confirm_project_ownership(normalized_url, black_box=True):
            raise ConfirmationRequiredError("Target ownership not confirmed. Aborting.")

        Workspace(workspace_path).initialize()
        from asta.persistence import PersistenceManager

        pm = PersistenceManager(workspace_path)
        project = Project.create(
            path=normalized_url,
            workspace_path=workspace_path,
            scope_types=selected_types,
            risk_approval=selected_risk,
            black_box=True,
        )
        project.ownership_confirmed = True
        project.authorization_confirmed = True
        if validated_storage_ref is not None:
            save_project_storage_state_ref(project, validated_storage_ref)
        project.save(workspace_path)
        pm.sync_project_record(project)

        from asta.audit import AuditFacade

        audit = AuditFacade(workspace_path / ".asta" / "asta.db")
        audit.target_authorized(
            actor_id="cli-user",
            actor_source="cli",
            target=normalized_url,
            reason="Project owner confirmed authorization during black-box URL intake.",
            metadata={"project_id": project.id, "ownership_confirmed": True, "intake_mode": "black_box"},
        )
        return project

    project_path = Path(path).resolve()
    config_data = load_project_configuration(project_path) or {}
    config_scope = config_data.get("scope", {})
    config_types = config_scope.get("types", [])
    selected_types = (
        normalize_scope_types(scope_types)
        if scope_types
        else (normalize_scope_types(config_types) if config_types else [])
    )
    selected_risk = risk_approval or config_scope.get("risk_approval", "high")
    execution = config_data.get("execution", {})
    config = ProjectConfig(
        timeout_seconds=execution.get("timeout_seconds", 300),
        max_workers=execution.get("max_workers", 1),
    )
    dependencies = ProjectDependencies(**config_data.get("dependencies", {}))
    credentials = ProjectCredentials(**config_data.get("credentials", {}))
    project_name = config_data.get("project", {}).get("name")

    existing = Project.load(str(project_path), workspace_path)
    if existing:
        raise ValueError(f"Project already exists: {existing.id} ({existing.name})")

    if confirm_ownership is False:
        raise ConfirmationRequiredError(
            "Project ownership/authorization confirmation is required; "
            "pass --confirm-ownership when running non-interactively."
        )
    if confirm_ownership is None and not confirm_project_ownership(str(project_path)):
        raise ConfirmationRequiredError("Project ownership not confirmed. Aborting.")

    # Do not create ASTA state until after explicit authorization.
    Workspace(workspace_path).initialize()
    from asta.persistence import PersistenceManager

    pm = PersistenceManager(workspace_path)
    project = Project.create(
        path=str(project_path),
        workspace_path=workspace_path,
        scope_types=selected_types,
        risk_approval=selected_risk,
        config=config,
        credentials=credentials,
        dependencies=dependencies,
        name=project_name,
    )
    project.ownership_confirmed = True
    project.authorization_confirmed = True
    if validated_storage_ref is not None:
        save_project_storage_state_ref(project, validated_storage_ref)
    project.save(workspace_path)
    pm.sync_project_record(project)

    from asta.audit import AuditFacade

    audit = AuditFacade(workspace_path / ".asta" / "asta.db")
    audit.target_authorized(
        actor_id="cli-user",
        actor_source="cli",
        target=project.source_path,
        reason="Project owner confirmed authorization during intake.",
        metadata={"project_id": project.id, "ownership_confirmed": True},
    )
    return project


# ==============================================================================
# Run/Plan Management (simplified for M1a)
# ==============================================================================


@dataclass
class Plan:
    """Versioned testing plan with provenance."""

    project_name: str
    plan_revision: int
    content_hash: str
    generated_at: str
    scope_types: list[str]
    risk_approval: str
    checks: list[dict] = field(default_factory=list)
    ai_off: bool = True

    def to_dict(self) -> dict:
        return {
            "project_name": self.project_name,
            "plan_revision": self.plan_revision,
            "content_hash": self.content_hash,
            "generated_at": self.generated_at,
            "scope_types": self.scope_types,
            "risk_approval": self.risk_approval,
            "checks": self.checks,
            "ai_off": self.ai_off,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Plan":
        return cls(
            project_name=data["project_name"],
            plan_revision=data["plan_revision"],
            content_hash=data["content_hash"],
            generated_at=data["generated_at"],
            scope_types=data["scope_types"],
            risk_approval=data["risk_approval"],
            checks=data["checks"],
            ai_off=data.get("ai_off", True),
        )

    def save(self, workspace_path: Path, project_id: str) -> None:
        runs_dir = workspace_path / ".asta" / "projects" / project_id / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)

        plan_file = runs_dir / f"plan_{self.plan_revision}.json"
        plan_file.write_text(json.dumps(self.to_dict(), indent=2))


# ==============================================================================
# Project.get_runs (static method)
# ==============================================================================


def _run_file_sort_key(path: Path) -> tuple[int, int, str]:
    """Sort key for run_*.json files: numeric revision first, then filename."""
    stem = path.stem
    if stem.startswith("run_"):
        num_part = stem[4:]
        if num_part.isdigit():
            return (0, int(num_part), path.name)
    return (1, 0, path.name)


def get_all_runs(workspace_path: Path) -> list[dict]:
    """Get all runs across all projects, sorted by revision number."""
    runs = []
    projects_dir = workspace_path / ".asta" / "projects"
    if not projects_dir.exists():
        return runs

    for project_dir in sorted(projects_dir.iterdir()):
        if not project_dir.is_dir():
            continue
        runs_dir = project_dir / "runs"
        if runs_dir.exists():
            for run_file in sorted(runs_dir.glob("run_*.json"), key=_run_file_sort_key):
                data = json.loads(run_file.read_text())
                runs.append(data)
    return runs


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    print("ASTA Models Module")
    print("Use: from asta.models import Project, ProjectProfile, Workspace")
    print("Project intake: project_add_command('/path/to/project')")
