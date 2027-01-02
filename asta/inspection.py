#!/usr/bin/env python3
"""
ASTA M1 Static Project Inspection Engine

Performs safe static analysis of projects without executing/importing modules.
Every fact has evidence; unknown remains unknown.
Deterministic rules only; no AI inference in M1.
"""

import ast
import json
import re
import subprocess
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from asta.fs_utils import DEFAULT_IGNORE_DIRS, iter_pruned_files

# ==============================================================================
# Inspection Result Models
# ==============================================================================


class FactConfidence(StrEnum):
    HIGH = "high"  # Direct evidence from files
    MEDIUM = "medium"  # Inferred from patterns
    LOW = "low"  # Heuristic match
    UNKNOWN = "unknown"  # Cannot determine


@dataclass
class InspectionFact:
    """A single fact discovered during inspection."""

    category: str  # language, framework, manifest, build, test, dependency, route, api, deployment
    name: str  # e.g., "fastapi", "pytest", "Dockerfile"
    value: str | None = None  # e.g., version, path
    confidence: FactConfidence = FactConfidence.UNKNOWN
    evidence: list[str] = field(default_factory=list)  # File paths, line numbers, patterns
    source: str = "static"  # static, heuristic, unknown

    def to_dict(self) -> dict:
        return {
            "category": self.category,
            "name": self.name,
            "value": self.value,
            "confidence": self.confidence.value,
            "evidence": self.evidence,
            "source": self.source,
        }


@dataclass
class InspectionResult:
    """Complete inspection result for a project."""

    project_path: str
    facts: list[InspectionFact] = field(default_factory=list)
    unknown_facts: list[str] = field(default_factory=list)  # Things we couldn't determine
    errors: list[str] = field(default_factory=list)  # Inspection errors (not failures)

    def get_facts_by_category(self, category: str) -> list[InspectionFact]:
        return [f for f in self.facts if f.category == category]

    def get_high_confidence_facts(self) -> list[InspectionFact]:
        return [
            f for f in self.facts if f.confidence in [FactConfidence.HIGH, FactConfidence.MEDIUM]
        ]

    def to_dict(self) -> dict:
        return {
            "project_path": self.project_path,
            "facts": [f.to_dict() for f in self.facts],
            "unknown_facts": self.unknown_facts,
            "errors": self.errors,
        }


# ==============================================================================
# Static Analysis Engine
# ==============================================================================


class StaticInspector:
    """Main static inspection engine - no module execution."""

    def __init__(self, project_path: Path):
        self.project_path = project_path.resolve()
        self.result = InspectionResult(project_path=str(self.project_path))
        self._visited_files: set[Path] = set()

    def inspect(self) -> InspectionResult:
        """Run complete static inspection."""
        # Run all detection modules
        self._detect_language()
        self._detect_manifests()
        self._detect_frameworks()
        self._detect_dependencies()
        self._detect_build_commands()
        self._detect_test_commands()
        self._detect_routes()
        self._detect_api_specs()
        self._detect_deployment_config()
        self._detect_docker_config()
        self._detect_ci_cd_config()
        self._detect_test_files()

        # Summarize unknowns
        self._summarize_unknowns()

        return self.result

    # ==========================================================================
    # Language Detection
    # ==========================================================================

    def _detect_language(self):
        """Detect primary programming language(s)."""
        language_indicators = {
            "python": {
                "files": [
                    "*.py",
                    "pyproject.toml",
                    "setup.py",
                    "setup.cfg",
                    "requirements.txt",
                    "Pipfile",
                    "poetry.lock",
                ],
                "patterns": ["import ", "from ", "def ", "class "],
            },
            "javascript": {
                "files": ["*.js", "*.jsx", "package.json", "yarn.lock", "pnpm-lock.yaml"],
                "patterns": ["import ", "export ", "const ", "function "],
            },
            "typescript": {
                "files": ["*.ts", "*.tsx", "tsconfig.json"],
                "patterns": ["interface ", "type ", ": string", ": number"],
            },
            "go": {
                "files": ["*.go", "go.mod", "go.sum"],
                "patterns": ["package ", "func ", "import "],
            },
            "java": {
                "files": ["*.java", "pom.xml", "build.gradle", "build.gradle.kts"],
                "patterns": ["public class", "import ", "package "],
            },
            "rust": {
                "files": ["*.rs", "Cargo.toml", "Cargo.lock"],
                "patterns": ["fn ", "struct ", "impl ", "use "],
            },
            "csharp": {
                "files": ["*.cs", "*.csproj", "*.sln"],
                "patterns": ["namespace ", "class ", "using "],
            },
            "ruby": {
                "files": ["*.rb", "Gemfile", "Gemfile.lock", "Rakefile"],
                "patterns": ["def ", "class ", "module ", "require "],
            },
            "php": {
                "files": ["*.php", "composer.json", "composer.lock"],
                "patterns": ["<?php", "namespace ", "class ", "function "],
            },
        }

        detected_languages = {}

        for lang, config in language_indicators.items():
            evidence = []
            score = 0

            # Check for indicator files
            for pattern in config["files"]:
                matches = list(iter_pruned_files(self.project_path, (pattern,), sort_entries=False))
                if matches:
                    evidence.extend([str(p.relative_to(self.project_path)) for p in matches[:5]])
                    score += 10

            # Check for language patterns in source files (limited sampling)
            if score > 0:
                source_files = []
                for sf in iter_pruned_files(self.project_path, ("*.py",), sort_entries=False):
                    source_files.append(sf)
                    if len(source_files) >= 10:
                        break
                for sf in source_files:
                    try:
                        content = sf.read_text(encoding="utf-8", errors="ignore")
                        for pat in config["patterns"]:
                            if pat in content:
                                evidence.append(
                                    f"{sf.relative_to(self.project_path)}: contains '{pat}'"
                                )
                                score += 1
                                break
                    except Exception:
                        pass

            if score > 0:
                confidence = (
                    FactConfidence.HIGH
                    if score >= 20
                    else FactConfidence.MEDIUM if score >= 10 else FactConfidence.LOW
                )
                self.result.facts.append(
                    InspectionFact(
                        category="language",
                        name=lang,
                        confidence=confidence,
                        evidence=evidence[:10],  # Limit evidence
                        source="static",
                    )
                )
                detected_languages[lang] = score

        # Mark primary language
        if detected_languages:
            primary = max(detected_languages, key=detected_languages.get)
            self.result.facts.append(
                InspectionFact(
                    category="language",
                    name="primary",
                    value=primary,
                    confidence=FactConfidence.HIGH,
                    evidence=[f"Primary language detected: {primary}"],
                    source="static",
                )
            )

            # Add multi-stack detection
            self._detect_stacks(detected_languages)
        else:
            self.result.unknown_facts.append("Primary programming language could not be determined")

    def _detect_stacks(self, detected_languages: dict[str, int]):
        """Detect technology stacks from languages and frameworks."""
        stack_definitions = {
            "python-backend": {
                "required_languages": ["python"],
                "frameworks": ["fastapi", "django", "flask", "starlette", "aiohttp", "sanic", "bottle", "pyramid", "falcon"],
                "confidence_boost": 20,
            },
            "python-cli": {
                "required_languages": ["python"],
                "frameworks": ["click", "typer", "argparse", "fire"],
                "confidence_boost": 15,
            },
            "python-ml": {
                "required_languages": ["python"],
                "frameworks": ["tensorflow", "torch", "pytorch", "sklearn", "scikit-learn", "xgboost", "lightgbm", "keras"],
                "confidence_boost": 20,
            },
            "javascript-frontend": {
                "required_languages": ["javascript", "typescript"],
                "frameworks": ["react", "vue", "svelte", "angular", "next", "nuxt"],
                "confidence_boost": 20,
            },
            "javascript-backend": {
                "required_languages": ["javascript", "typescript"],
                "frameworks": ["express", "koa", "fastify", "nest", "hapi"],
                "confidence_boost": 20,
            },
            "go-backend": {
                "required_languages": ["go"],
                "frameworks": ["gin", "echo", "fiber", "chi", "gorilla", "mux"],
                "confidence_boost": 20,
            },
            "go-simple": {
                "required_languages": ["go"],
                "frameworks": [],  # No framework required - simple Go module
                "confidence_boost": 15,
            },
            "java-backend": {
                "required_languages": ["java"],
                "frameworks": ["spring", "springboot", "quarkus", "micronaut", "helidon"],
                "confidence_boost": 20,
            },
            "csharp-backend": {
                "required_languages": ["csharp"],
                "frameworks": ["aspnetcore", "dotnet"],
                "confidence_boost": 20,
            },
            "rust-backend": {
                "required_languages": ["rust"],
                "frameworks": ["actix", "warp", "axum", "rocket", "tide"],
                "confidence_boost": 20,
            },
            "rust-cli": {
                "required_languages": ["rust"],
                "frameworks": ["clap", "structopt"],
                "confidence_boost": 15,
            },
        }

        # Get detected frameworks
        detected_frameworks = set()
        for fact in self.result.facts:
            if fact.category == "framework":
                detected_frameworks.add(fact.name.lower())

        stacks = []
        for stack_name, stack_def in stack_definitions.items():
            # Check required languages
            required_langs = stack_def["required_languages"]
            if not any(lang in detected_languages for lang in required_langs):
                continue

            # Check frameworks (skip if no frameworks required for this stack)
            frameworks = stack_def.get("frameworks", [])
            framework_match = True
            if frameworks:
                framework_match = any(fw in detected_frameworks for fw in frameworks)
                if not framework_match:
                    continue

            score = sum(detected_languages.get(lang, 0) for lang in required_langs)
            score += stack_def["confidence_boost"]

            stacks.append({
                "name": stack_name,
                "score": score,
                "languages": required_langs,
                "frameworks": [fw for fw in stack_def["frameworks"] if fw in detected_frameworks],
            })

        # Sort by score
        stacks.sort(key=lambda x: x["score"], reverse=True)

        # Add top stacks as facts
        for stack in stacks[:3]:  # Top 3 stacks
            confidence = FactConfidence.HIGH if stack["score"] > 50 else FactConfidence.MEDIUM
            self.result.facts.append(
                InspectionFact(
                    category="stack",
                    name=stack["name"],
                    confidence=confidence,
                    evidence=[
                        f"Languages: {', '.join(stack['languages'])}",
                        f"Frameworks: {', '.join(stack['frameworks'])}",
                    ],
                    source="static",
                )
            )

    # ==========================================================================
    # Manifest Detection
    # ==========================================================================

    def _detect_manifests(self):
        """Detect project manifest/build files."""
        manifest_patterns = {
            "python": {
                "pyproject.toml": "Python project metadata (PEP 621)",
                "setup.py": "Python setuptools setup script",
                "setup.cfg": "Python setuptools configuration",
                "requirements.txt": "Python pip requirements",
                "Pipfile": "Python Pipenv dependencies",
                "Pipfile.lock": "Python Pipenv locked dependencies",
                "poetry.lock": "Python Poetry locked dependencies",
                "requirements-dev.txt": "Python dev requirements",
                "requirements-test.txt": "Python test requirements",
            },
            "javascript": {
                "package.json": "Node.js package manifest",
                "package-lock.json": "npm lock file",
                "yarn.lock": "Yarn lock file",
                "pnpm-lock.yaml": "pnpm lock file",
                "bower.json": "Bower manifest (deprecated)",
            },
            "go": {"go.mod": "Go module definition", "go.sum": "Go module checksums"},
            "java": {
                "pom.xml": "Maven project descriptor",
                "build.gradle": "Gradle build script (Groovy)",
                "build.gradle.kts": "Gradle build script (Kotlin)",
                "settings.gradle": "Gradle settings",
                "settings.gradle.kts": "Gradle settings (Kotlin)",
            },
            "rust": {"Cargo.toml": "Cargo package manifest", "Cargo.lock": "Cargo lock file"},
            "csharp": {"*.csproj": "C# project file", "*.sln": "Visual Studio solution"},
            "ruby": {
                "Gemfile": "Ruby Bundler dependencies",
                "Gemfile.lock": "Bundler locked dependencies",
            },
            "php": {
                "composer.json": "Composer package manifest",
                "composer.lock": "Composer lock file",
            },
            "docker": {
                "Dockerfile": "Docker container definition",
                "docker-compose.yml": "Docker Compose configuration",
                "docker-compose.yaml": "Docker Compose configuration",
                ".dockerignore": "Docker ignore file",
            },
            "kubernetes": {
                "k8s/*.yaml": "Kubernetes manifests",
                "k8s/*.yml": "Kubernetes manifests",
                "helm/Chart.yaml": "Helm chart",
                "helm/values.yaml": "Helm values",
            },
            "terraform": {"*.tf": "Terraform configuration", "*.tfvars": "Terraform variables"},
        }

        ignore_dirs = {".git", ".venv", "venv", "node_modules", ".pytest_cache", "__pycache__", ".asta", "dist", "build"}
        for _category, patterns in manifest_patterns.items():
            for pattern, description in patterns.items():
                matches = list(
                    iter_pruned_files(
                        self.project_path,
                        (pattern,),
                        ignore_dirs=ignore_dirs,
                        sort_entries=False,
                    )
                )

                for match in matches:
                    try:
                        rel_path = match.relative_to(self.project_path)
                        self.result.facts.append(
                            InspectionFact(
                                category="manifest",
                                name=pattern,
                                value=str(rel_path),
                                confidence=FactConfidence.HIGH,
                                evidence=[f"Found {pattern}: {description}"],
                                source="static",
                            )
                        )
                    except Exception:
                        pass

    # ==========================================================================
    # Framework Detection
    # ==========================================================================

    def _detect_frameworks(self):
        """Detect web/application frameworks from configuration files."""
        framework_patterns = {
            "python": {
                "fastapi": ["fastapi", "FastAPI"],
                "django": ["django", "Django"],
                "flask": ["flask", "Flask"],
                "starlette": ["starlette", "Starlette"],
                "tornado": ["tornado"],
                "aiohttp": ["aiohttp"],
                "sanic": ["sanic"],
                "bottle": ["bottle"],
                "pyramid": ["pyramid"],
                "cherrypy": ["cherrypy"],
                "falcon": ["falcon"],
                "quart": ["quart"],
                "pydantic": ["pydantic"],
                "sqlalchemy": ["sqlalchemy"],
                "alembic": ["alembic"],
                "celery": ["celery"],
                "pytest": ["pytest"],
                "httpx": ["httpx"],
                "requests": ["requests"],
                "uvicorn": ["uvicorn"],
                "gunicorn": ["gunicorn"],
            },
            "javascript": {
                "express": ["express"],
                "koa": ["koa"],
                "fastify": ["fastify"],
                "nest": ["@nestjs/core", "@nestjs/common"],
                "next": ["next"],
                "nuxt": ["nuxt"],
                "react": ["react"],
                "vue": ["vue"],
                "svelte": ["svelte"],
                "angular": ["@angular/core"],
                "jest": ["jest"],
                "mocha": ["mocha"],
                "vitest": ["vitest"],
                "playwright": ["playwright"],
                "cypress": ["cypress"],
                "webpack": ["webpack"],
                "vite": ["vite"],
                "esbuild": ["esbuild"],
            },
            "go": {
                "gin": ["github.com/gin-gonic/gin"],
                "echo": ["github.com/labstack/echo"],
                "fiber": ["github.com/gofiber/fiber"],
                "chi": ["github.com/go-chi/chi"],
                "gorilla/mux": ["github.com/gorilla/mux"],
                "gorm": ["gorm.io/gorm"],
                "sqlx": ["github.com/jmoiron/sqlx"],
                "testify": ["github.com/stretchr/testify"],
            },
        }

        for _lang, frameworks in framework_patterns.items():
            # Check manifest files for framework dependencies
            manifest_files = [
                "pyproject.toml",
                "setup.py",
                "requirements.txt",
                "Pipfile",
                "package.json",
                "go.mod",
                "Cargo.toml",
                "pom.xml",
                "build.gradle",
            ]

            # Also check common subdirectories for manifests
            subdirs = ["", "frontend/", "backend/", "client/", "server/", "app/", "calculator/"]

            for subdir in subdirs:
                for manifest in manifest_files:
                    manifest_path = self.project_path / subdir / manifest
                    if manifest_path.exists():
                        try:
                            content = manifest_path.read_text(encoding="utf-8", errors="ignore").lower()
                            for fw_name, patterns in frameworks.items():
                                for pattern in patterns:
                                    if pattern.lower() in content:
                                        self.result.facts.append(
                                            InspectionFact(
                                                category="framework",
                                                name=fw_name,
                                                confidence=FactConfidence.HIGH,
                                                evidence=[f"Found in {subdir}{manifest}: {pattern}"],
                                                source="static",
                                            )
                                        )
                                        # Also add as tool config for pytest
                                        if fw_name == "pytest" and manifest in [
                                            "pyproject.toml",
                                            "setup.cfg",
                                            "pytest.ini",
                                        ]:
                                            self.result.facts.append(
                                                InspectionFact(
                                                    category="tool",
                                                    name="pytest",
                                                    confidence=FactConfidence.HIGH,
                                                    evidence=[f"Found pytest config in {manifest}"],
                                                    source="static",
                                                )
                                            )
                                        break  # One match per framework per manifest
                        except Exception:
                            pass

    # ==========================================================================
    # Dependency Detection
    # ==========================================================================

    def _detect_dependencies(self):
        """Detect project dependencies from lock files and manifests."""
        dep_files = {
            "requirements.txt": self._parse_requirements_txt,
            "requirements-dev.txt": self._parse_requirements_txt,
            "requirements-test.txt": self._parse_requirements_txt,
            "Pipfile.lock": self._parse_pipfile_lock,
            "poetry.lock": self._parse_poetry_lock,
            "package-lock.json": self._parse_package_lock,
            "yarn.lock": self._parse_yarn_lock,
            "go.sum": self._parse_go_sum,
            "Cargo.lock": self._parse_cargo_lock,
            "composer.lock": self._parse_composer_lock,
        }

        for filename, parser in dep_files.items():
            path = self.project_path / filename
            if path.exists():
                try:
                    deps = parser(path)
                    for dep in deps:
                        self.result.facts.append(
                            InspectionFact(
                                category="dependency",
                                name=dep["name"],
                                value=dep.get("version"),
                                confidence=FactConfidence.HIGH,
                                evidence=[
                                    f"Found in {filename}: {dep['name']}=={dep.get('version', 'unknown')}"
                                ],
                                source="static",
                            )
                        )
                except Exception as e:
                    self.result.errors.append(f"Failed to parse {filename}: {e}")

    def _parse_requirements_txt(self, path: Path) -> list[dict]:
        """Parse requirements.txt format."""
        deps = []
        content = path.read_text(encoding="utf-8", errors="ignore")
        for line in content.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and not line.startswith("-"):
                parts = re.split(r"[=<>!~]", line)
                name = parts[0].strip()
                version = line[len(name) :].strip() if len(line) > len(name) else None
                deps.append({"name": name, "version": version})
        return deps

    def _parse_pipfile_lock(self, path: Path) -> list[dict]:
        import json

        data = json.loads(path.read_text())
        deps = []
        for section in ["default", "develop"]:
            for name, info in data.get(section, {}).items():
                deps.append({"name": name, "version": info.get("version", "").removeprefix("==")})
        return deps

    def _parse_poetry_lock(self, path: Path) -> list[dict]:
        import toml

        data = toml.loads(path.read_text())
        deps = []
        for pkg in data.get("package", []):
            deps.append({"name": pkg["name"], "version": pkg["version"]})
        return deps

    def _parse_package_lock(self, path: Path) -> list[dict]:
        import json

        data = json.loads(path.read_text())
        deps = []
        for name, info in data.get("dependencies", {}).items():
            deps.append({"name": name, "version": info.get("version")})
        return deps

    def _parse_yarn_lock(self, path: Path) -> list[dict]:
        deps = []
        content = path.read_text()
        for line in content.splitlines():
            if line.startswith('"') and "@" in line:
                parts = line.split("@")
                name = parts[0].strip('"')
                version = parts[1].split()[0] if len(parts) > 1 else None
                deps.append({"name": name, "version": version})
        return deps

    def _parse_go_sum(self, path: Path) -> list[dict]:
        deps = []
        content = path.read_text()
        for line in content.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                deps.append({"name": parts[0], "version": parts[1]})
        return deps

    def _parse_cargo_lock(self, path: Path) -> list[dict]:
        import toml

        data = toml.loads(path.read_text())
        deps = []
        for pkg in data.get("package", []):
            deps.append({"name": pkg["name"], "version": pkg["version"]})
        return deps

    def _parse_composer_lock(self, path: Path) -> list[dict]:
        import json

        data = json.loads(path.read_text())
        deps = []
        for pkg in data.get("packages", []):
            deps.append({"name": pkg["name"], "version": pkg["version"]})
        return deps

    # ==========================================================================
    # Build/Test Command Detection
    # ==========================================================================

    def _detect_build_commands(self):
        """Detect build commands from project configuration."""
        build_patterns = {
            "python": {
                "files": ["pyproject.toml", "setup.py", "setup.cfg", "Makefile", "makefile"],
                "commands": [
                    "pip install -e .",
                    "python setup.py build",
                    "pip wheel .",
                    "poetry build",
                    "pipx build",
                ],
            },
            "javascript": {
                "files": ["package.json", "Makefile", "makefile"],
                "commands": ["npm run build", "yarn build", "pnpm build", "npm run compile"],
            },
            "go": {
                "files": ["go.mod", "Makefile", "makefile"],
                "commands": ["go build", "go build ./..."],
            },
            "rust": {
                "files": ["Cargo.toml", "Makefile", "makefile"],
                "commands": ["cargo build", "cargo build --release"],
            },
            "java": {
                "files": ["pom.xml", "build.gradle", "build.gradle.kts"],
                "commands": ["mvn compile", "mvn package", "./gradlew build", "./gradlew assemble"],
            },
            "docker": {
                "files": ["Dockerfile", "docker-compose.yml", "docker-compose.yaml"],
                "commands": ["docker build .", "docker-compose build"],
            },
        }

        for _lang, config in build_patterns.items():
            for pattern_file in config["files"]:
                if pattern_file in ["Makefile", "makefile"]:
                    matches = list(self.project_path.glob(pattern_file))
                else:
                    matches = (
                        [self.project_path / pattern_file]
                        if (self.project_path / pattern_file).exists()
                        else []
                    )

                if matches:
                    for cmd in config["commands"]:
                        self.result.facts.append(
                            InspectionFact(
                                category="build_command",
                                name=cmd,
                                confidence=FactConfidence.MEDIUM,
                                evidence=[f"Inferred from {matches[0].name}"],
                                source="heuristic",
                            )
                        )

    def _detect_test_commands(self):
        """Detect test commands from project configuration."""
        test_patterns = {
            "python": {
                "files": [
                    "pytest.ini",
                    "pyproject.toml",
                    "setup.cfg",
                    "tox.ini",
                    "Makefile",
                    "makefile",
                ],
                "commands": ["pytest", "pytest -v", "pytest --cov", "tox", "python -m pytest"],
            },
            "javascript": {
                "files": [
                    "package.json",
                    "jest.config.js",
                    "jest.config.ts",
                    "vitest.config.ts",
                    "Makefile",
                ],
                "commands": ["npm test", "yarn test", "pnpm test", "jest", "vitest", "mocha"],
            },
            "go": {
                "files": ["go.mod", "Makefile", "makefile"],
                "commands": ["go test ./...", "go test -v ./...", "go test -race ./..."],
            },
            "rust": {
                "files": ["Cargo.toml", "Makefile", "makefile"],
                "commands": ["cargo test", "cargo test --all"],
            },
            "java": {
                "files": ["pom.xml", "build.gradle", "build.gradle.kts"],
                "commands": ["mvn test", "./gradlew test"],
            },
        }

        test_patterns = {
            "python": ["test_*.py", "*_test.py"],
            "javascript": [
                "jest.config.js",
                "jest.config.ts",
                "jest.config.mjs",
                "jest.config.cjs",
                "vitest.config.ts",
                "vitest.config.js",
                "vitest.config.mts",
                "vitest.config.mjs",
                "playwright.config.ts",
                "playwright.config.js",
                "playwright.config.mjs",
            ],
            "go": ["go.mod", "Makefile", "makefile"],
        }

        ignore_dirs = {
            ".git",
            ".venv",
            "venv",
            "node_modules",
            ".pytest_cache",
            "__pycache__",
            ".asta",
            "dist",
            "build",
        }
        config_files = [
            "pytest.ini",
            "jest.config.js",
            "jest.config.ts",
            "jest.config.mjs",
            "jest.config.cjs",
            "vitest.config.ts",
            "vitest.config.js",
            "vitest.config.mts",
            "vitest.config.mjs",
            "playwright.config.ts",
            "playwright.config.js",
            "playwright.config.mjs",
        ]
        for cfg in config_files:
            matches = list(
                iter_pruned_files(self.project_path, (cfg,), ignore_dirs=ignore_dirs)
            )
            for match in matches:
                rel_path = match.relative_to(self.project_path).as_posix()
                self.result.facts.append(
                    InspectionFact(
                        category="tool",
                        name=cfg,
                        value=rel_path,
                        confidence=FactConfidence.HIGH,
                        evidence=[f"Found test config: {rel_path}"],
                        source="static",
                    )
                )

        # Fallback per-root command detection
        _ = test_patterns
        command_patterns = {
            "python": {
                "files": [
                    "pytest.ini",
                    "pyproject.toml",
                    "setup.cfg",
                    "tox.ini",
                    "Makefile",
                    "makefile",
                ],
                "commands": ["pytest", "pytest -v", "pytest --cov", "tox", "python -m pytest"],
            },
            "javascript": {
                "files": [
                    "package.json",
                    "jest.config.js",
                    "jest.config.ts",
                    "vitest.config.ts",
                    "vitest.config.js",
                    "Makefile",
                ],
                "commands": ["npm test", "yarn test", "pnpm test", "jest", "vitest", "mocha"],
            },
            "go": {
                "files": ["go.mod", "Makefile", "makefile"],
                "commands": ["go test ./...", "go test -v ./...", "go test -race ./..."],
            },
            "rust": {
                "files": ["Cargo.toml", "Makefile", "makefile"],
                "commands": ["cargo test", "cargo test --all"],
            },
            "java": {
                "files": ["pom.xml", "build.gradle", "build.gradle.kts"],
                "commands": ["mvn test", "./gradlew test"],
            },
        }

        for _lang, config in command_patterns.items():
            for pattern_file in config["files"]:
                if pattern_file in ["Makefile", "makefile"]:
                    matches = list(self.project_path.glob(pattern_file))
                else:
                    matches = list(
                        iter_pruned_files(
                            self.project_path,
                            (pattern_file,),
                            ignore_dirs=ignore_dirs,
                            sort_entries=False,
                        )
                    )

                if matches:
                    for cmd in config["commands"]:
                        self.result.facts.append(
                            InspectionFact(
                                category="test_command",
                                name=cmd,
                                confidence=FactConfidence.MEDIUM,
                                evidence=[
                                    f"Inferred from {matches[0].relative_to(self.project_path).as_posix()}"
                                ],
                                source="heuristic",
                            )
                        )

    # ==========================================================================
    # Route/API Spec Detection
    # ==========================================================================

    def _detect_routes(self):
        """Detect API routes from source code (static analysis only)."""
        # Look for route definitions in Python/JS/TS files (pruned)
        python_files: list[Path] = []
        for pf in iter_pruned_files(self.project_path, ("*.py",), sort_entries=False):
            python_files.append(pf)
            if len(python_files) >= 50:
                break
        js_files: list[Path] = []
        for jf in iter_pruned_files(self.project_path, ("*.js",), sort_entries=False):
            js_files.append(jf)
            if len(js_files) >= 50:
                break
        ts_count = 0
        for tf in iter_pruned_files(self.project_path, ("*.ts",), sort_entries=False):
            js_files.append(tf)
            ts_count += 1
            if ts_count >= 50:
                break

        route_patterns = [
            (
                r'@app\.(get|post|put|delete|patch|head|options)\s*\(\s*["\']([^"\']+)',
                "fastapi/flask",
            ),
            (r'@router\.(get|post|put|delete|patch|head|options)\s*\(\s*["\']([^"\']+)', "fastapi"),
            (r'app\.(get|post|put|delete|patch)\s*\(\s*["\']([^"\']+)', "express-like"),
            (r'router\.(get|post|put|delete|patch)\s*\(\s*["\']([^"\']+)', "express"),
            (r'Route\s*\(\s*["\']([^"\']+)', "generic"),
        ]

        # Check Python files
        for py_file in python_files:
            try:
                content = py_file.read_text(encoding="utf-8", errors="ignore")
                for pattern, framework in route_patterns:
                    matches = re.findall(pattern, content)
                    for match in matches:
                        if isinstance(match, tuple):
                            method, path = match[0], match[1]
                        else:
                            method = "GET"
                            path = match
                        self.result.facts.append(
                            InspectionFact(
                                category="route",
                                name=f"{method.upper()} {path}",
                                value=framework,
                                confidence=FactConfidence.MEDIUM,
                                evidence=[f"Found in {py_file.relative_to(self.project_path)}"],
                                source="static",
                            )
                        )
            except Exception:
                pass

        # Check JavaScript/TypeScript files for Express-style routes
        js_route_patterns = [
            (r'app\.(get|post|put|delete|patch)\s*\(\s*["\']([^"\']+)', "express"),
            (r'router\.(get|post|put|delete|patch)\s*\(\s*["\']([^"\']+)', "express"),
        ]

        for js_file in js_files:
            try:
                content = js_file.read_text(encoding="utf-8", errors="ignore")
                for pattern, framework in js_route_patterns:
                    matches = re.findall(pattern, content)
                    for match in matches:
                        if isinstance(match, tuple):
                            method, path = match[0], match[1]
                        else:
                            method = "GET"
                            path = match
                        self.result.facts.append(
                            InspectionFact(
                                category="route",
                                name=f"{method.upper()} {path}",
                                value=framework,
                                confidence=FactConfidence.MEDIUM,
                                evidence=[f"Found in {js_file.relative_to(self.project_path)}"],
                                source="static",
                            )
                        )
            except Exception:
                pass

    def _detect_api_specs(self):
        """Detect OpenAPI/Swagger specifications."""
        spec_files = [
            "openapi.json",
            "openapi.yaml",
            "openapi.yml",
            "swagger.json",
            "swagger.yaml",
            "swagger.yml",
            "api.json",
            "api.yaml",
            "api.yml",
            "spec.json",
            "spec.yaml",
            "spec.yml",
        ]

        for spec_file in spec_files:
            path = self.project_path / spec_file
            if path.exists():
                try:
                    if path.suffix == ".json":
                        spec = json.loads(path.read_text(encoding="utf-8-sig"))
                    else:
                        import yaml

                        spec = yaml.safe_load(path.read_text(encoding="utf-8-sig"))

                    openapi_version = spec.get("openapi") or spec.get("swagger")
                    title = spec.get("info", {}).get("title", "Unknown API")
                    version = spec.get("info", {}).get("version", "unknown")

                    self.result.facts.append(
                        InspectionFact(
                            category="api_spec",
                            name=title,
                            value=f"OpenAPI {openapi_version or 'unknown'}",
                            confidence=FactConfidence.HIGH,
                            evidence=[f"Found {spec_file}: {title} v{version}"],
                            source="static",
                        )
                    )
                except Exception as e:
                    self.result.errors.append(f"Failed to parse {spec_file}: {e}")

    # ==========================================================================
    # Deployment Configuration
    # ==========================================================================

    def _detect_deployment_config(self):
        """Detect deployment configuration files."""
        deploy_patterns = {
            "kubernetes": [
                "k8s/*.yaml",
                "k8s/*.yml",
                "manifests/*.yaml",
                "manifests/*.yml",
                "deploy/*.yaml",
                "deploy/*.yml",
                "helm/Chart.yaml",
            ],
            "docker": ["Dockerfile", "docker-compose.yml", "docker-compose.yaml", ".dockerignore"],
            "terraform": ["*.tf", "*.tfvars"],
            "ansible": ["playbook.yml", "playbook.yaml", "site.yml", "site.yaml", "roles/"],
            "helm": ["helm/Chart.yaml", "helm/values.yaml", "helm/values-*.yaml"],
            "serverless": ["serverless.yml", "serverless.yaml", "serverless.ts"],
            "github_actions": [".github/workflows/*.yml", ".github/workflows/*.yaml"],
            "gitlab_ci": [".gitlab-ci.yml", ".gitlab-ci.yaml"],
            "circleci": [".circleci/config.yml"],
            "azure_pipelines": ["azure-pipelines.yml", "azure-pipelines.yaml"],
            "jenkins": ["Jenkinsfile", "Jenkinsfile.declarative"],
            "aws": ["template.yaml", "template.yml", "samconfig.toml"],
            "gcp": ["cloudbuild.yaml", "app.yaml", "app.yml"],
        }

        for category, patterns in deploy_patterns.items():
            for pattern in patterns:
                if "*" in pattern:
                    matches = list(
                        iter_pruned_files(
                            self.project_path,
                            (pattern,),
                            ignore_dirs=DEFAULT_IGNORE_DIRS,
                            sort_entries=False,
                        )
                    )
                else:
                    matches = (
                        [self.project_path / pattern]
                        if (self.project_path / pattern).exists()
                        else []
                    )

                for match in matches:
                    try:
                        rel_path = match.relative_to(self.project_path)
                        self.result.facts.append(
                            InspectionFact(
                                category="deployment",
                                name=category,
                                value=str(rel_path),
                                confidence=FactConfidence.HIGH,
                                evidence=[f"Found deployment config: {rel_path}"],
                                source="static",
                            )
                        )
                    except Exception:
                        pass

    def _detect_docker_config(self):
        """Detect Docker configuration details."""
        dockerfile = self.project_path / "Dockerfile"
        if dockerfile.exists():
            try:
                content = dockerfile.read_text(encoding="utf-8", errors="ignore")
                lines = content.splitlines()

                base_image = None
                exposed_ports = []
                workdir = None
                user = None

                for line in lines:
                    line = line.strip()
                    if line.startswith("FROM "):
                        base_image = line[5:].strip()
                    elif line.startswith("EXPOSE "):
                        ports = line[7:].strip().split()
                        exposed_ports.extend(ports)
                    elif line.startswith("WORKDIR "):
                        workdir = line[8:].strip()
                    elif line.startswith("USER "):
                        user = line[5:].strip()

                self.result.facts.append(
                    InspectionFact(
                        category="docker",
                        name="Dockerfile",
                        value=base_image,
                        confidence=FactConfidence.HIGH,
                        evidence=[
                            f"Base: {base_image}",
                            f"Ports: {exposed_ports}",
                            f"Workdir: {workdir}",
                            f"User: {user}",
                        ],
                        source="static",
                    )
                )
            except Exception as e:
                self.result.errors.append(f"Failed to parse Dockerfile: {e}")

        # Docker Compose
        for compose_file in ["docker-compose.yml", "docker-compose.yaml"]:
            path = self.project_path / compose_file
            if path.exists():
                try:
                    import yaml

                    compose = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
                    services = list(compose.get("services", {}).keys())
                    self.result.facts.append(
                        InspectionFact(
                            category="docker",
                            name="docker-compose",
                            value=f"{len(services)} services",
                            confidence=FactConfidence.HIGH,
                            evidence=[f"Services: {', '.join(services)}"],
                            source="static",
                        )
                    )
                except Exception as e:
                    self.result.errors.append(f"Failed to parse {compose_file}: {e}")

    def _detect_ci_cd_config(self):
        """Detect CI/CD pipeline configuration."""
        ci_files = {
            ".github/workflows": "GitHub Actions",
            ".gitlab-ci.yml": "GitLab CI",
            ".circleci/config.yml": "CircleCI",
            "azure-pipelines.yml": "Azure Pipelines",
            "Jenkinsfile": "Jenkins",
            ".travis.yml": "Travis CI",
            "bitbucket-pipelines.yml": "Bitbucket Pipelines",
            ".drone.yml": "Drone CI",
            "cloudbuild.yaml": "Google Cloud Build",
            "appveyor.yml": "AppVeyor",
        }

        for pattern, name in ci_files.items():
            if "*" in pattern:
                matches = list(
                    iter_pruned_files(
                        self.project_path,
                        (pattern,),
                        ignore_dirs=DEFAULT_IGNORE_DIRS,
                        sort_entries=False,
                    )
                )
            else:
                matches = (
                    [self.project_path / pattern] if (self.project_path / pattern).exists() else []
                )

            for match in matches:
                try:
                    rel_path = match.relative_to(self.project_path)
                    self.result.facts.append(
                        InspectionFact(
                            category="ci_cd",
                            name=name,
                            value=str(rel_path),
                            confidence=FactConfidence.HIGH,
                            evidence=[f"Found CI/CD config: {rel_path}"],
                            source="static",
                        )
                    )
                except Exception:
                    pass

    def _detect_test_files(self):
        """Detect test files and classify unit/integration tests by evidence."""
        ignore_dirs = {
            ".git",
            ".venv",
            "venv",
            "node_modules",
            ".pytest_cache",
            "__pycache__",
            ".asta",
            "dist",
            "build",
        }
        test_patterns = {
            "python": ["test_*.py", "*_test.py"],
            "javascript": [
                "*.test.js",
                "*.test.jsx",
                "*.test.ts",
                "*.test.tsx",
                "*.spec.js",
                "*.spec.jsx",
                "*.spec.ts",
                "*.spec.tsx",
                "__tests__/*.js",
                "__tests__/*.jsx",
                "__tests__/*.ts",
                "__tests__/*.tsx",
            ],
            "go": ["*_test.go"],
            "rust": ["*.rs"],
            "java": ["*Test.java", "*Tests.java", "*TestCase.java"],
            "csharp": ["*Tests.cs", "*Test.cs"],
        }

        total_test_files = 0
        for lang, patterns in test_patterns.items():
            matches = set(
                iter_pruned_files(
                    self.project_path,
                    tuple(patterns),
                    ignore_dirs=ignore_dirs,
                    sort_entries=False,
                )
            )
            if not matches:
                continue

            ordered_matches = sorted(matches)
            total_test_files += len(ordered_matches)
            relative_paths = [
                path.relative_to(self.project_path).as_posix() for path in ordered_matches
            ]
            self.result.facts.append(
                InspectionFact(
                    category="test_file",
                    name=f"{lang} test files",
                    value=str(len(ordered_matches)),
                    confidence=FactConfidence.HIGH,
                    evidence=[f"Found test file: {path}" for path in relative_paths],
                    source="static",
                )
            )

            if lang in {"python", "javascript"}:
                integration_matches = [
                    path
                    for path in ordered_matches
                    if any(
                        part.lower() in {"integration", "integrations"}
                        for part in path.relative_to(self.project_path).parts[:-1]
                    )
                    or "integration" in path.stem.lower()
                ]
                if integration_matches:
                    integration_paths = [
                        path.relative_to(self.project_path).as_posix()
                        for path in integration_matches
                    ]
                    self.result.facts.append(
                        InspectionFact(
                            category="test_file",
                            name=f"{lang} integration test files",
                            value=str(len(integration_matches)),
                            confidence=FactConfidence.HIGH,
                            evidence=[
                                f"Found integration test: {path}" for path in integration_paths
                            ],
                            source="static",
                        )
                    )

        if total_test_files == 0:
            self.result.unknown_facts.append("No test files detected")

    # ==========================================================================
    # Summary
    # ==========================================================================

    def _summarize_unknowns(self):
        """Summarize things we couldn't determine."""
        if not self.result.facts:
            self.result.unknown_facts.append("No facts could be determined from static analysis")

        # Check for critical unknowns
        has_language = any(f.category == "language" for f in self.result.facts)
        if not has_language:
            self.result.unknown_facts.append("Primary programming language undetermined")

        has_manifest = any(f.category == "manifest" for f in self.result.facts)
        if not has_manifest:
            self.result.unknown_facts.append("No recognized project manifests found")

        has_test = any(f.category in ["test_command", "test_file"] for f in self.result.facts)
        if not has_test:
            self.result.unknown_facts.append("No test configuration detected")


# ==============================================================================
# Public API
# ==============================================================================


def inspect_project(project_path: str) -> InspectionResult:
    """Main entry point for project inspection."""
    inspector = StaticInspector(Path(project_path))
    return inspector.inspect()


def inspect_project_to_json(project_path: str) -> str:
    """Inspect project and return JSON result."""
    result = inspect_project(project_path)
    return json.dumps(result.to_dict(), indent=2)


def extract_project_context(
    project_path: str,
    *,
    target_files: list[str] | None = None,
    char_budget: int = 16_000,
    project_id: str | None = None,
    pages: list[Any] | None = None,
) -> Any:
    """Extract deterministic bounded SymbolContextExtractor slices without importing code."""
    from asta.context_extractor import SymbolContextExtractor

    extractor = SymbolContextExtractor(Path(project_path), char_budget=char_budget)
    return extractor.extract_bundle(target_files=target_files, project_id=project_id, pages=pages)


def save_project_context(workspace_path: Path, project_id: str, bundle: Any) -> Path:
    """Persist redacted ContextBundle under .asta/projects/<id>/context/symbol_context.json."""
    from asta.fs_utils import atomic_write_text, validate_safe_id

    validate_safe_id(project_id, kind="project ID")
    target_dir = Path(workspace_path) / ".asta" / "projects" / project_id / "context"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "symbol_context.json"
    if hasattr(bundle, "project_id"):
        bundle.project_id = project_id
    atomic_write_text(target, bundle.model_dump_json(indent=2))
    return target


def load_project_context(workspace_path: Path, project_id: str) -> Any | None:
    """Load persisted ContextBundle from .asta/projects/<id>/context/symbol_context.json."""
    from asta.context_extractor import ContextBundle
    from asta.fs_utils import validate_safe_id

    try:
        validate_safe_id(project_id, kind="project ID")
    except ValueError:
        return None
    target = Path(workspace_path) / ".asta" / "projects" / project_id / "context" / "symbol_context.json"
    if not target.is_file():
        return None
    try:
        return ContextBundle.model_validate_json(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ==============================================================================
# Git change inspection (ASTA-212, FR-INS-007) — read-only, argv-list only
# ==============================================================================

_GIT_REF_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._/-]{0,127}|HEAD|@)(([~^]\d*){0,3})$"
)
_GIT_IGNORE_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", ".asta", "__pycache__", "dist", "build", ".pytest_cache"}
)
_CODE_EXTENSIONS = frozenset(
    {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".java", ".cs", ".rb", ".php"}
)
_IGNORED_EXTENSIONS = frozenset({".md", ".rst", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico"})
_UNCERTAIN_BASENAMES = frozenset(
    {
        "conftest.py",
        "__init__.py",
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "package.json",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "go.mod",
        "go.sum",
        "requirements.txt",
        "Cargo.toml",
        "Cargo.lock",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
    }
)


@dataclass
class ChangedFilesResult:
    """Read-only git diff result for regression scoping (ASTA-212)."""

    base_ref: str
    resolved_ref: str
    changed_files: list[str] = field(default_factory=list)
    added_files: list[str] = field(default_factory=list)
    deleted_files: list[str] = field(default_factory=list)
    renamed_files: list[tuple[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "base_ref": self.base_ref,
            "resolved_ref": self.resolved_ref,
            "changed_files": list(self.changed_files),
            "added_files": list(self.added_files),
            "deleted_files": list(self.deleted_files),
            "renamed_files": [list(pair) for pair in self.renamed_files],
        }


@dataclass
class ChangedMapping:
    """Changed files mapped to impacted tests with explicit uncertainty."""

    impacted_files: list[str] = field(default_factory=list)
    uncertain_files: list[str] = field(default_factory=list)
    ignored_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "impacted_files": list(self.impacted_files),
            "uncertain_files": list(self.uncertain_files),
            "ignored_files": list(self.ignored_files),
        }


def validate_git_ref(base_ref: str) -> str:
    """Strictly sanitize a git ref before it reaches argv (FR-INS-007)."""
    if not isinstance(base_ref, str) or not base_ref or base_ref.strip() != base_ref:
        raise ValueError(f"Invalid git ref: {base_ref!r}")
    if ".." in base_ref or base_ref.startswith("-") or "@{" in base_ref:
        raise ValueError(f"Invalid git ref: {base_ref!r}")
    if base_ref.endswith(("/", ".")) or "//" in base_ref:
        raise ValueError(f"Invalid git ref: {base_ref!r}")
    if not _GIT_REF_RE.match(base_ref):
        raise ValueError(f"Invalid git ref: {base_ref!r}")
    return base_ref


def _run_git(source_root: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", "-C", str(source_root), *args],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ValueError("git executable not found; --changed-since requires git") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("git command timed out") from exc


def inspect_git_diff(source_root: Path, base_ref: str) -> ChangedFilesResult:
    """Read-only diff of ``base_ref`` against the working tree (ASTA-212).

    The ref is sanitized, then resolved to a commit SHA before diffing so the
    recorded provenance cannot be retargeted between resolution and diff.
    """
    ref = validate_git_ref(base_ref)
    root = Path(source_root).resolve()
    top = _run_git(root, ["rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        raise ValueError(f"'{root}' is not inside a git repository")
    toplevel = top.stdout.decode("utf-8", errors="replace").strip()
    if Path(toplevel).resolve() != root:
        raise ValueError(
            "git repository root differs from the project root; "
            "--changed-since must run at the repository root"
        )
    resolved = _run_git(root, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    if resolved.returncode != 0:
        raise ValueError(f"Unknown git ref: {ref!r}")
    sha = resolved.stdout.decode("utf-8", errors="replace").strip()

    diff = _run_git(root, ["diff", "--name-status", "-z", sha, "--"])
    if diff.returncode != 0:
        raise ValueError(f"git diff failed: {diff.stderr.decode('utf-8', errors='replace').strip()}")
    tokens = diff.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    changed: set[str] = set()
    added: set[str] = set()
    deleted: set[str] = set()
    renamed: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        status = tokens[idx].strip()
        idx += 1
        if not status:
            continue
        if status[0] in ("R", "C"):
            if idx + 1 >= len(tokens):
                break
            old_path, new_path = tokens[idx], tokens[idx + 1]
            idx += 2
            changed.update({old_path, new_path})
            added.add(new_path)
            if status[0] == "R":
                deleted.add(old_path)
                renamed.append((old_path, new_path))
            # C (copy): the source path still exists — not a deletion/rename.
        else:
            if idx >= len(tokens):
                break
            path = tokens[idx]
            idx += 1
            changed.add(path)
            if status[0] == "A":
                added.add(path)
            elif status[0] == "D":
                deleted.add(path)

    untracked = _run_git(root, ["ls-files", "--others", "--exclude-standard", "-z"])
    if untracked.returncode == 0:
        for path in untracked.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
            if path:
                changed.add(path)
                added.add(path)

    return ChangedFilesResult(
        base_ref=ref,
        resolved_ref=sha,
        changed_files=sorted(changed),
        added_files=sorted(added),
        deleted_files=sorted(deleted),
        renamed_files=sorted(renamed),
    )


def _is_test_file(rel_posix: str) -> bool:
    name = Path(rel_posix).name
    lower = name.lower()
    if lower.endswith(".py"):
        return name.startswith("test_") or name.endswith("_test.py")
    if lower.endswith("_test.go"):
        return True
    if ".test." in lower or ".spec." in lower:
        return True
    if lower.endswith("test.java") or lower.endswith("tests.java"):
        return True
    if lower.endswith("tests.cs") or lower.endswith("test.cs"):
        return True
    return False


def _python_module_of(rel_posix: str) -> str:
    stem = rel_posix[:-3] if rel_posix.endswith(".py") else rel_posix
    parts = [p for p in stem.split("/") if p and p != "."]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _inventory_source_files(source_root: Path) -> list[str]:
    root = Path(source_root).resolve()
    found: list[str] = []
    if not root.is_dir():
        return found
    for path in iter_pruned_files(root, ("*",), ignore_dirs=_GIT_IGNORE_DIRS, sort_entries=False):
        # Symlinked FILES are included (os.walk followlinks=False still yields file entries);
        # broken links fail is_file().
        if not path.is_file():
            continue
        found.append(path.relative_to(root).as_posix())
    return sorted(found)


def _python_import_edges(source_root: Path, files: list[str]) -> dict[str, set[str]]:
    """Map imported file -> importing files via static ast parsing (no exec)."""
    module_to_file: dict[str, str] = {}
    for rel in files:
        if rel.endswith(".py"):
            module_to_file.setdefault(_python_module_of(rel), rel)

    def resolve(name: str) -> str | None:
        if name in module_to_file:
            return module_to_file[name]
        suffix_matches = [
            path for module, path in module_to_file.items() if module.endswith("." + name)
        ]
        return sorted(suffix_matches)[0] if suffix_matches else None

    edges: dict[str, set[str]] = {}
    for rel in files:
        if not rel.endswith(".py"):
            continue
        try:
            tree = ast.parse(
                (source_root / rel).read_text(encoding="utf-8", errors="ignore"), rel
            )
        except (OSError, SyntaxError, ValueError):
            continue
        imported_names: list[str] = []
        package = _python_module_of(rel)
        if not rel.endswith("__init__.py"):
            package = package.rsplit(".", 1)[0] if "." in package else ""
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_names.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                # `from pkg import mod` imports BOTH pkg and pkg.mod: the
                # submodule edge is the one that matters for impact, and
                # missing it silently drops the real importer (false narrow).
                if node.level:
                    base_parts = package.split(".") if package else []
                    keep = max(len(base_parts) - (node.level - 1), 0)
                    base = ".".join(base_parts[:keep])
                    if node.module:
                        imported_names.append(".".join([base, node.module]) if base else node.module)
                        imported_names.extend(
                            ".".join([base, node.module, a.name]) if base else f"{node.module}.{a.name}"
                            for a in node.names
                        )
                    else:
                        imported_names.append(base)
                        imported_names.extend(
                            ".".join([base, a.name]) if base else a.name for a in node.names
                        )
                elif node.module:
                    imported_names.append(node.module)
                    imported_names.extend(f"{node.module}.{a.name}" for a in node.names)
        for name in imported_names:
            if not name:
                continue
            target = resolve(name)
            if target is None and "." in name:
                target = resolve(name.rsplit(".", 1)[0])
            if target and target != rel:
                edges.setdefault(target, set()).add(rel)
    return edges


def map_changed_files_to_tests(source_root: Path, changed: ChangedFilesResult) -> ChangedMapping:
    """Map changed files to impacted test files (ASTA-212).

    Python impact uses a static import graph; other languages use naming
    conventions. Anything that cannot be mapped confidently is reported as
    uncertain so callers fall back to the full suite (FR-INS-007).
    """
    root = Path(source_root).resolve()
    files = _inventory_source_files(root)
    test_files = [f for f in files if _is_test_file(f)]
    edges = _python_import_edges(root, [f for f in files if f.endswith(".py")])

    def naming_matches(changed_rel: str) -> list[str]:
        stem = Path(changed_rel).stem
        lowered = stem.lower()
        matches: list[str] = []
        for candidate in test_files:
            cstem = Path(candidate).stem.lower()
            if lowered and (
                cstem == f"test_{lowered}"
                or cstem == f"{lowered}_test"
                or cstem.startswith(f"{lowered}.test")
                or cstem.startswith(f"{lowered}.spec")
                or cstem == f"{lowered}_test"
            ):
                matches.append(candidate)
        return matches

    impacted: set[str] = set()
    uncertain: set[str] = set()
    ignored: set[str] = set()

    if len(changed.changed_files) > 25:
        uncertain.update(changed.changed_files)
        return ChangedMapping(
            impacted_files=sorted(impacted),
            uncertain_files=sorted(uncertain),
            ignored_files=sorted(ignored),
        )

    for rel in changed.changed_files:
        name = Path(rel).name
        suffix = Path(rel).suffix.lower()
        if name in _UNCERTAIN_BASENAMES or ".github/" in f"/{rel}" or name == "Jenkinsfile":
            uncertain.add(rel)
            continue
        if suffix in _IGNORED_EXTENSIONS:
            ignored.add(rel)
            continue
        if _is_test_file(rel):
            if rel in test_files or (root / rel).exists():
                impacted.add(rel)
            else:
                ignored.add(rel)  # deleted test file: nothing live to select
            continue
        if suffix not in _CODE_EXTENSIONS:
            # Unknown/data extensions (fixtures, templates, schemas) can affect
            # tests invisibly to import analysis — uncertain, never ignored.
            uncertain.add(rel)
            continue
        # Code file: import-graph impact (Python) + naming fallback.
        found: set[str] = set()
        conftest_mediated = False
        if rel.endswith(".py"):
            queue = [rel]
            seen = {rel}
            while queue:
                current = queue.pop()
                for importer in sorted(edges.get(current, set())):
                    if importer not in seen:
                        seen.add(importer)
                        queue.append(importer)
            found.update(f for f in seen if f != rel and _is_test_file(f))
            # conftest.py fixtures reach tests without import edges; if the
            # impact path passes through any conftest, scope is unknowable.
            conftest_mediated = any(
                Path(f).name == "conftest.py" for f in seen if f != rel
            )
        found.update(naming_matches(rel))
        if found:
            impacted.update(found)
        if conftest_mediated:
            uncertain.add(rel)
        elif not rel.endswith(".py"):
            # No JS/TS/Go/Java/C# import graph exists: naming matches are a
            # hint, not proof — always fall back to the full suite.
            uncertain.add(rel)
        elif not found:
            uncertain.add(rel)

    return ChangedMapping(
        impacted_files=sorted(impacted),
        uncertain_files=sorted(uncertain - impacted),
        ignored_files=sorted(ignored),
    )


# ==============================================================================
# CLI Integration
# ==============================================================================

if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        result = inspect_project(sys.argv[1])
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print("Usage: python -m asta.inspection <project_path>")
