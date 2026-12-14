"""Canonical coverage measurement types and parsers (ASTA-210, ADR-038).

Coverage is *measured* only when a tool emits a real coverage artifact.
Parsers never invent values: a missing branch metric stays ``None`` and an
absent artifact means the run reports ``"not measured"`` (FR-EVAL-010).
Rates are fractions in ``[0.0, 1.0]``; percentages are derived, never stored.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PerFileCoverage:
    """Line/branch coverage for a single source file."""

    path: str
    line_rate: float
    branch_rate: float | None = None
    covered_lines: int | None = None
    total_lines: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path:
            raise ValueError("per-file coverage path is required")
        for name, rate in (("line_rate", self.line_rate), ("branch_rate", self.branch_rate)):
            if rate is None and name == "branch_rate":
                continue
            if isinstance(rate, bool) or not isinstance(rate, (int, float)):
                raise ValueError(f"per-file {name} must be a number")
            if not 0.0 <= float(rate) <= 1.0:
                raise ValueError(f"per-file {name} out of range [0, 1]: {rate}")
        for name, count in (
            ("covered_lines", self.covered_lines),
            ("total_lines", self.total_lines),
        ):
            if count is None:
                continue
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError(f"per-file {name} must be a non-negative int")
        if (
            self.covered_lines is not None
            and self.total_lines is not None
            and self.covered_lines > self.total_lines
        ):
            raise ValueError("per-file covered_lines exceeds total_lines")

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "line_rate": self.line_rate,
            "branch_rate": self.branch_rate,
            "covered_lines": self.covered_lines,
            "total_lines": self.total_lines,
        }


@dataclass(frozen=True)
class CoverageReport:
    """Run-level measured coverage from a single tool."""

    line_rate: float
    branch_rate: float | None
    per_file: tuple[PerFileCoverage, ...]
    tool: str
    artifact_id: str | None = None

    def __post_init__(self) -> None:
        if not 0.0 <= self.line_rate <= 1.0:
            raise ValueError(f"line_rate out of range [0, 1]: {self.line_rate}")
        if self.branch_rate is not None and not 0.0 <= self.branch_rate <= 1.0:
            raise ValueError(f"branch_rate out of range [0, 1]: {self.branch_rate}")
        if not self.tool:
            raise ValueError("coverage tool is required")

    @property
    def line_percent(self) -> float:
        return self.line_rate * 100.0

    @property
    def branch_percent(self) -> float | None:
        return None if self.branch_rate is None else self.branch_rate * 100.0

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "line_rate": self.line_rate,
            "branch_rate": self.branch_rate,
            "tool": self.tool,
            "per_file": [f.to_dict() for f in self.per_file],
        }
        if self.artifact_id is not None:
            data["artifact_id"] = self.artifact_id
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CoverageReport:
        entries: list[PerFileCoverage] = []
        raw_files = data.get("per_file", [])
        if isinstance(raw_files, list):
            for item in raw_files:
                if not isinstance(item, dict) or "path" not in item or "line_rate" not in item:
                    continue
                try:
                    entries.append(
                        PerFileCoverage(
                            path=str(item["path"]),
                            line_rate=float(item["line_rate"]),
                            branch_rate=(
                                float(item["branch_rate"])
                                if item.get("branch_rate") is not None
                                else None
                            ),
                            covered_lines=item.get("covered_lines"),
                            total_lines=item.get("total_lines"),
                        )
                    )
                except (TypeError, ValueError):
                    continue  # drop malformed per-file entries, keep the headline
        per_file = tuple(entries)
        return cls(
            line_rate=float(data["line_rate"]),
            branch_rate=data.get("branch_rate"),
            per_file=per_file,
            tool=str(data["tool"]),
            artifact_id=data.get("artifact_id"),
        )


def normalize_coverage_dict(raw: Any) -> dict[str, Any] | None:
    """Validate a stored coverage mapping; return the canonical dict or None.

    Used by reporting so a malformed stored value is never presented as a
    measurement — it falls back to ``"not measured"`` with an integrity note.
    """
    if not isinstance(raw, dict):
        return None
    try:
        report = CoverageReport.from_dict(raw)
    except (KeyError, TypeError, ValueError):
        return None
    return report.to_dict()


def _rate_from_percent(value: Any) -> float:
    percent = float(value)
    if not 0.0 <= percent <= 100.0:
        raise ValueError(f"coverage percent out of range [0, 100]: {percent}")
    return percent / 100.0


def parse_pytest_cov_json(data: dict[str, Any]) -> CoverageReport:
    """Parse coverage.py JSON (``pytest --cov-report=json:...`` output).

    coverage.py 7.x JSON fields (doc/faq.rst, coverage/jsonreport.py):
    - totals.percent_covered          = combined (statements + branches) rate
    - totals.percent_statements_covered = line-only rate (authoritative for lines)
    - totals.percent_branches_covered   = branch-only rate (when branches measured)
    - totals.covered_lines / num_statements
    - totals.covered_branches / num_branches
    """
    totals = data.get("totals")
    files = data.get("files")
    if not isinstance(totals, dict):
        raise ValueError("pytest-cov JSON missing totals object")

    # Line rate: prefer percent_statements_covered; fall back to covered_lines/num_statements.
    line_rate: float
    if "percent_statements_covered" in totals:
        line_rate = _rate_from_percent(totals["percent_statements_covered"])
    elif "covered_lines" in totals and totals.get("num_statements"):
        line_rate = totals["covered_lines"] / totals["num_statements"]
    elif "percent_covered" in totals:
        # Legacy/combined rate - last resort. Documented as combined when branches present.
        line_rate = _rate_from_percent(totals["percent_covered"])
    else:
        raise ValueError("pytest-cov JSON missing line coverage metric")

    # Branch rate: percent_branches_covered when branches were measured (num_branches > 0).
    branch_rate: float | None = None
    if totals.get("num_branches", 0) > 0 and "percent_branches_covered" in totals:
        branch_rate = _rate_from_percent(totals["percent_branches_covered"])
    elif totals.get("num_branches", 0) > 0 and "covered_branches" in totals and totals.get("num_branches"):
        branch_rate = totals["covered_branches"] / totals["num_branches"]

    per_file: list[PerFileCoverage] = []
    if isinstance(files, dict):
        for path in sorted(files):
            entry = files[path]
            summary = entry.get("summary") if isinstance(entry, dict) else None
            if not isinstance(summary, dict):
                continue
            # Per-file line rate: prefer percent_statements_covered.
            if "percent_statements_covered" in summary:
                file_line_rate = _rate_from_percent(summary["percent_statements_covered"])
            elif "covered_lines" in summary and summary.get("num_statements"):
                file_line_rate = summary["covered_lines"] / summary["num_statements"]
            elif "percent_covered" in summary:
                file_line_rate = _rate_from_percent(summary["percent_covered"])
            else:
                continue
            file_branch_rate: float | None = None
            if summary.get("num_branches", 0) > 0 and "percent_branches_covered" in summary:
                file_branch_rate = _rate_from_percent(summary["percent_branches_covered"])
            elif summary.get("num_branches", 0) > 0 and "covered_branches" in summary and summary.get("num_branches"):
                file_branch_rate = summary["covered_branches"] / summary["num_branches"]
            per_file.append(
                PerFileCoverage(
                    path=path,
                    line_rate=file_line_rate,
                    branch_rate=file_branch_rate,
                    covered_lines=summary.get("covered_lines"),
                    total_lines=summary.get("num_statements"),
                )
            )
    return CoverageReport(
        line_rate=line_rate, branch_rate=branch_rate, per_file=tuple(per_file), tool="pytest-cov"
    )


def parse_jest_coverage_summary(data: dict[str, Any]) -> CoverageReport:
    """Parse Jest/Vitest ``coverage-summary.json``."""
    total = data.get("total")
    if not isinstance(total, dict):
        raise ValueError("jest coverage summary missing 'total'")
    total_lines = total.get("lines") or {}
    if "pct" not in total_lines:
        raise ValueError("jest coverage summary missing total.lines.pct")
    line_rate = _rate_from_percent(total_lines["pct"])
    branch_rate: float | None = None
    total_branches = total.get("branches") or {}
    if "pct" in total_branches and total_branches.get("total"):
        branch_rate = _rate_from_percent(total_branches["pct"])

    def _per_file(path: str, entry: dict[str, Any]) -> PerFileCoverage | None:
        lines = entry.get("lines") or {}
        if "pct" not in lines:
            return None
        branches = entry.get("branches") or {}
        file_branch = (
            _rate_from_percent(branches["pct"])
            if "pct" in branches and branches.get("total")
            else None
        )
        return PerFileCoverage(
            path=path,
            line_rate=_rate_from_percent(lines["pct"]),
            branch_rate=file_branch,
            covered_lines=lines.get("covered"),
            total_lines=lines.get("total"),
        )

    per_file: list[PerFileCoverage] = []
    for path in sorted(data):
        if path == "total" or not isinstance(data[path], dict):
            continue
        parsed = _per_file(path, data[path])
        if parsed is not None:
            per_file.append(parsed)
    return CoverageReport(
        line_rate=line_rate, branch_rate=branch_rate, per_file=tuple(per_file), tool="jest"
    )


def parse_go_coverprofile(text: str) -> CoverageReport:
    """Parse ``go test -coverprofile`` text (statement-weighted)."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines or not lines[0].startswith("mode:"):
        raise ValueError("go coverprofile missing 'mode:' header")
    # path -> [covered_stmts, total_stmts]
    stats: dict[str, list[int]] = {}
    for line in lines[1:]:
        # file:startLine.startCol,endLine.endCol numStmt count
        try:
            location, num_stmt_raw, count_raw = line.rsplit(" ", 2)
            path = location.split(":", 1)[0]
            num_stmt = int(num_stmt_raw)
            count = int(count_raw)
        except (ValueError, IndexError) as exc:
            raise ValueError(f"malformed go coverprofile line: {line!r}") from exc
        if not path or num_stmt < 0:
            raise ValueError(f"malformed go coverprofile line: {line!r}")
        bucket = stats.setdefault(path, [0, 0])
        bucket[1] += num_stmt
        if count > 0:
            bucket[0] += num_stmt
    total_covered = sum(v[0] for v in stats.values())
    total_all = sum(v[1] for v in stats.values())
    if total_all <= 0:
        raise ValueError("go coverprofile contains no statements")
    per_file = tuple(
        PerFileCoverage(
            path=path,
            line_rate=(covered / total) if total else 0.0,
            branch_rate=None,
            covered_lines=covered,
            total_lines=total,
        )
        for path, (covered, total) in sorted(stats.items())
    )
    return CoverageReport(
        line_rate=total_covered / total_all,
        branch_rate=None,
        per_file=per_file,
        tool="go cover",
    )


def merge_coverage_reports(reports: list[CoverageReport]) -> CoverageReport | None:
    """Merge reports as a per-file union across all tools present.

    The headline rate is derived from the merged per-file covered/total
    counts (max covered per file across reports), never an average of
    headline rates — an average of two partial measurements is itself a
    fabricated number. Polyglot runs merge every tool's files into one
    statement-weighted headline (no tool is silently dropped); the tool
    label records all contributing tools. Branch rate is the conservative
    minimum, present only when every report measured branches. Reports
    without per-file totals fall back to the single most comprehensive
    measured report.
    """
    if not reports:
        return None
    if len(reports) == 1:
        return reports[0]
    same = list(reports)
    tool = "+".join(sorted({r.tool for r in same}))

    files: dict[str, PerFileCoverage] = {}
    for report in same:
        for item in report.per_file:
            existing = files.get(item.path)
            if existing is None:
                files[item.path] = item
                continue
            covered = max(existing.covered_lines or 0, item.covered_lines or 0)
            total = max(existing.total_lines or 0, item.total_lines or 0)
            branch_candidates = [
                b for b in (existing.branch_rate, item.branch_rate) if b is not None
            ]
            files[item.path] = PerFileCoverage(
                path=item.path,
                line_rate=(covered / total) if total else max(existing.line_rate, item.line_rate),
                branch_rate=min(branch_candidates) if branch_candidates else None,
                covered_lines=covered,
                total_lines=total,
            )

    total_all = sum(f.total_lines or 0 for f in files.values())
    covered_all = sum(f.covered_lines or 0 for f in files.values())
    if files and total_all > 0 and all(f.total_lines is not None for f in files.values()):
        line_rate = covered_all / total_all
    else:
        # No usable per-file totals: the most comprehensive single measured
        # report (largest statement count) is the only honest headline.
        best = max(same, key=lambda r: sum(f.total_lines or 0 for f in r.per_file))
        return best

    branches = [r.branch_rate for r in same if r.branch_rate is not None]
    branch_rate = min(branches) if len(branches) == len(same) else None
    return CoverageReport(
        line_rate=line_rate,
        branch_rate=branch_rate,
        per_file=tuple(files[p] for p in sorted(files)),
        tool=tool,
    )
