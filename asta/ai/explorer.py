"""Bounded exploratory Playwright browser agent (ASTA-303, v1.6.0).

Navigates strictly inside an isolated ``DockerSandbox`` (``asta-worker-playwright:1.1``)
with ASTA's allowlisted HTTP/CONNECT proxy, enforcing strict origin confinement,
``--max-steps`` and wall-clock ceilings, canary/secret redaction, artifact capture
(screenshots + Playwright traces), and signed candidate Playwright draft synthesis
into ``.asta/drafts/``. Exploratory runs never assign ``Passed``/``Failed`` verdicts
without an explicit oracle.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from asta.ai.generator import validate_generated_draft
from asta.ai.prompts import (
    ExploreGuidancePayload,
    SynthesizedDraftPayload,
    SynthesizedTestFile,
    build_explore_draft_prompts,
    build_explore_guidance_prompts,
)
from asta.audit import (
    AuditActorType,
    AuditEventType,
    AuditFacade,
    AuditSeverity,
    SecretRedactor,
)
from asta.credentials import CredentialInjectionManager
from asta.draft_manifest import (
    DRAFT_MANIFEST_FILENAME,
    DraftFileEntry,
    DraftManifest,
    compute_draft_dir_hashes,
)
from asta.models import Project, normalize_black_box_url
from asta.worker.auth_session import STORAGE_STATE_FILENAME, contains_any_canary, write_private_file
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.layout_audit import (
    build_layout_audit_snippet,
    parse_browsers_list,
    parse_viewports_list,
)
from asta.worker.runner import WorkerRunner
from asta.worker.sandbox import ExecutionRequest, NetworkPolicy, ResourceLimits

PLAYWRIGHT_IMAGE = "asta-worker-playwright:1.1"
logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _origin_for_url(url: str) -> str:
    parsed = urlsplit(url)
    host = (
        f"[{parsed.hostname.lower()}]"
        if parsed.hostname and ":" in parsed.hostname
        else (parsed.hostname or "").lower()
    )
    default_port = 443 if parsed.scheme == "https" else 80
    if parsed.port and parsed.port != default_port:
        return f"{parsed.scheme}://{host}:{parsed.port}"
    return f"{parsed.scheme}://{host}"


class ExploreOutcome(StrEnum):
    """Outcome classification for one bounded exploratory run."""

    COMPLETED = "completed"
    DOCKER_UNAVAILABLE = "docker_unavailable"
    BLOCKED = "blocked"
    TIMED_OUT = "timed_out"


class ExploreFinding(BaseModel):
    """Single observational finding detected during exploratory navigation."""

    model_config = ConfigDict(extra="forbid")

    finding_id: str
    category: Literal[
        "console_error",
        "page_error",
        "http_4xx",
        "http_5xx",
        "request_failed",
        "broken_asset",
        "layout_overflow",
        "element_overlap",
        "clipped_text",
        "contrast_low",
        "a11y_violation",
        "nav_error",
    ]
    severity: Literal["high", "medium", "low"] = "medium"
    url: str
    step_index: int = 1
    detail: str
    status_code: int | None = None
    selector: str | None = None
    viewport: str | None = None
    theme: str | None = None
    browser: str | None = None
    screenshot_path: str | None = None
    trace_path: str | None = None
    expectation_source: Literal["defined_universal_check", "ai_inferred"] = (
        "defined_universal_check"
    )


class ExploreStepRecord(BaseModel):
    """Single executed exploration step inside the browser sandbox."""

    model_config = ConfigDict(extra="forbid")

    step: int
    action: str
    url: str
    title: str | None = None
    status_code: int | None = None
    note: str = ""


class ExploreConfig(BaseModel):
    """Bounded configuration for ``ExploratoryBrowserAgent``."""

    model_config = ConfigDict(extra="forbid")

    target_url: str
    max_steps: int = Field(default=10, ge=1, le=30)
    max_wall_clock_seconds: int = Field(default=120, ge=15, le=600)
    max_files: int = Field(default=3, ge=1, le=10)
    focus: str | None = None
    allow_private_targets: bool = False
    allow_loopback_targets: bool = False
    allowed_hosts: list[str] = Field(default_factory=list)
    storage_state_ref: str | None = None
    sidecar: dict[str, Any] | None = None
    output_dir: Path | None = None
    viewports: list[str] = Field(default_factory=lambda: ["mobile", "desktop"])
    browser: Literal["chromium", "firefox", "webkit"] = "chromium"

    @field_validator("viewports")
    @classmethod
    def _validate_viewports(cls, value: list[str]) -> list[str]:
        parse_viewports_list(value)
        return value


class ExplorationReport(BaseModel):
    """Structured observational report produced by ``ExploratoryBrowserAgent``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    explore_id: str
    project_id: str
    target_url: str
    origin: str
    outcome: ExploreOutcome
    verdict: Literal["Inconclusive"] = "Inconclusive"
    expectation_source: Literal["defined_universal_check", "ai_inferred"] = "ai_inferred"
    max_steps: int
    steps_executed: int = 0
    focus: str | None = None
    visited_urls: list[str] = Field(default_factory=list)
    discovered_routes: list[str] = Field(default_factory=list)
    skipped_off_origin: list[str] = Field(default_factory=list)
    steps: list[ExploreStepRecord] = Field(default_factory=list)
    findings: list[ExploreFinding] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    trace_file: str | None = None
    draft_dir: str | None = None
    draft_bundle_sha256: str | None = None
    draft_files: list[str] = Field(default_factory=list)
    duration_seconds: float = 0.0
    tokens_used: int = 0
    message: str = ""
    explored_at: str = Field(default_factory=_utc_now_iso)


_NODE_EXPLORE_SCRIPT = r"""
import fs from 'fs';
import { createRequire } from 'module';

const requireGlobal = createRequire('/usr/lib/node_modules/_asta_anchor.js');
const requireLocal = createRequire(import.meta.url);

function loadPlaywright() {
  for (const mod of ['playwright', '@playwright/test']) {
    for (const req of [requireGlobal, requireLocal]) {
      try { return req(mod); } catch (_) {}
    }
  }
  throw new Error('Playwright module is not installed in container');
}

function resolveAxe() {
  for (const cand of ['axe-core', '/usr/lib/node_modules/axe-core', '/usr/local/lib/node_modules/axe-core']) {
    for (const req of [requireGlobal, requireLocal]) {
      try { return req.resolve(cand); } catch (_) {}
    }
  }
  return null;
}

async function runA11yCheck(page) {
  const axePath = resolveAxe();
  if (axePath) {
    try {
      await page.addScriptTag({ content: fs.readFileSync(axePath, 'utf8') });
      const res = await page.evaluate(async () => await window.axe.run());
      if (res && Array.isArray(res.violations)) {
        return res.violations.slice(0, 15).map((v) => ({
          id: v.id || 'axe',
          impact: v.impact || 'medium',
          description: (v.help || v.description || v.id || '').slice(0, 240),
        }));
      }
    } catch (_) {}
  }
  return await page.evaluate(() => {
    const out = [];
    if (!(document.documentElement.getAttribute('lang') || '').trim()) {
      out.push({ id: 'html-has-lang', impact: 'serious', description: 'Document root <html> missing lang attribute' });
    }
    if (!(document.title || '').trim()) {
      out.push({ id: 'document-title', impact: 'serious', description: 'Document missing <title>' });
    }
    if (!document.querySelector('main,[role="main"]')) {
      out.push({ id: 'landmark-one-main', impact: 'moderate', description: 'Missing <main> or [role="main"] landmark' });
    }
    return out;
  });
}

__ASTA_LAYOUT_AUDIT_SNIPPET__

async function main() {
  const cfg = JSON.parse(fs.readFileSync('/workspace/outputs/explore_config.json', 'utf8'));
  const startUrl = cfg.target_url;
  const maxSteps = Math.max(1, Math.min(30, Number(cfg.max_steps || 10)));
  const focus = String(cfg.focus || '').trim().toLowerCase();
  const priorityPaths = Array.isArray(cfg.priority_paths) ? cfg.priority_paths : [];
  const defaultViewports = [
    { name: 'mobile', width: 390, height: 844 },
    { name: 'desktop', width: 1280, height: 720 },
  ];
  const viewports = Array.isArray(cfg.viewports) && cfg.viewports.length > 0
    ? cfg.viewports
    : defaultViewports;
  const primaryViewport = viewports.find((v) => v.name === 'desktop') || viewports[0];
  const theme = typeof cfg.theme === 'string' && cfg.theme ? cfg.theme : 'light';
  const startOrigin = new URL(startUrl).origin;

  const pw = loadPlaywright();
  const browserName = ['chromium', 'firefox', 'webkit'].includes(cfg.browser)
    ? cfg.browser
    : 'chromium';
  const browserType = pw[browserName];
  if (!browserType) {
    throw new Error(`Playwright browser engine '${browserName}' is not installed in container`);
  }
  const proxyServer = process.env.HTTPS_PROXY || process.env.HTTP_PROXY || null;
  const launchOpts = { headless: true };
  if (browserName === 'chromium') {
    const launchArgs = ['--disable-dev-shm-usage'];
    if (proxyServer) {
      launchOpts.proxy = { server: proxyServer };
      launchArgs.push('--proxy-bypass-list=<-loopback>');
    }
    launchOpts.args = launchArgs;
  } else if (browserName === 'firefox') {
    if (proxyServer) {
      launchOpts.proxy = { server: proxyServer };
      launchOpts.firefoxUserPrefs = {
        'network.proxy.allow_hijacking_localhost': true,
        'network.proxy.no_proxies_on': '',
      };
    }
  } else if (browserName === 'webkit') {
    if (proxyServer) {
      launchOpts.proxy = { server: proxyServer };
    }
  }
  const browser = await browserType.launch(launchOpts);
  const ctxOpts = {
    ignoreHTTPSErrors: true,
    viewport: { width: primaryViewport.width, height: primaryViewport.height },
  };
  if (cfg.storage_state_path && fs.existsSync(cfg.storage_state_path)) {
    ctxOpts.storageState = cfg.storage_state_path;
  }
  const context = await browser.newContext(ctxOpts);
  await context.tracing.start({ screenshots: true, snapshots: true });

  const steps = [];
  const findings = [];
  const visitedUrls = [];
  const discoveredRoutes = [];
  const skippedOffOrigin = [];
  const screenshots = [];
  const queued = [];
  const seenQueue = new Set();

  const enqueueUrl = (rawUrl, front = false) => {
    try {
      const u = new URL(rawUrl, startUrl);
      if (u.origin !== startOrigin) {
        if (!skippedOffOrigin.includes(u.origin)) skippedOffOrigin.push(u.origin);
        return;
      }
      u.hash = '';
      const clean = u.toString();
      if (!discoveredRoutes.includes(clean)) discoveredRoutes.push(clean);
      if (!seenQueue.has(clean)) {
        seenQueue.add(clean);
        if (front || (focus && clean.toLowerCase().includes(focus))) {
          queued.unshift(clean);
        } else {
          queued.push(clean);
        }
      }
    } catch (_) {}
  };

  for (const p of priorityPaths) enqueueUrl(String(p), true);
  enqueueUrl(startUrl, true);

  const page = await context.newPage();
  let currentStep = 0;
  let stepFindings = [];
  const pushStepFinding = (entry) => {
    if (stepFindings.length < 100) stepFindings.push(entry);
  };

  page.on('pageerror', (err) => {
    pushStepFinding({
      category: 'page_error',
      severity: 'high',
      url: page.url() || startUrl,
      step_index: Math.max(1, currentStep),
      detail: String(err).slice(0, 300),
    });
  });
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      pushStepFinding({
        category: 'console_error',
        severity: 'medium',
        url: page.url() || startUrl,
        step_index: Math.max(1, currentStep),
        detail: msg.text().slice(0, 300),
      });
    }
  });
  page.on('response', (resp) => {
    const status = resp.status();
    if (status >= 400) {
      pushStepFinding({
        category: status >= 500 ? 'http_5xx' : 'http_4xx',
        severity: status >= 500 ? 'high' : 'medium',
        url: resp.url().slice(0, 300),
        step_index: Math.max(1, currentStep),
        status_code: status,
        detail: `HTTP ${status} from ${resp.url().slice(0, 220)}`,
      });
    }
  });
  page.on('requestfailed', (req) => {
    pushStepFinding({
      category: 'request_failed',
      severity: 'medium',
      url: req.url().slice(0, 300),
      step_index: Math.max(1, currentStep),
      detail: `Request failed: ${(req.failure() && req.failure().errorText) || 'unknown'}`,
    });
  });

  try {
    let idx = 0;
    while (currentStep < maxSteps && idx < queued.length) {
      const target = queued[idx++];
      currentStep += 1;
      stepFindings = [];
      let statusCode = null;
      let title = null;
      try {
        const resp = await page.goto(target, { waitUntil: 'domcontentloaded', timeout: 15000 });
        statusCode = resp ? resp.status() : null;
        title = await page.title();
        if (!visitedUrls.includes(target)) visitedUrls.push(target);

        const domCheck = await page.evaluate(() => {
          const hrefs = Array.from(document.querySelectorAll('a[href]')).map((a) => a.href).slice(0, 50);
          const brokenImgs = Array.from(document.querySelectorAll('img'))
            .filter((img) => img.complete && img.naturalWidth === 0)
            .map((img) => img.getAttribute('src') || '<img>')
            .slice(0, 10);
          const clickableCount = document.querySelectorAll('button:not([disabled]),[role="button"]').length;
          return { hrefs, brokenImgs, clickableCount };
        });

        for (const h of domCheck.hrefs) enqueueUrl(h, false);
        for (const src of domCheck.brokenImgs) {
          pushStepFinding({
            category: 'broken_asset',
            severity: 'medium',
            url: target,
            step_index: currentStep,
            detail: `Broken image asset failed to load: ${String(src).slice(0, 160)}`,
          });
        }
        const a11y = await runA11yCheck(page);
        for (const v of a11y) {
          pushStepFinding({
            category: 'a11y_violation',
            severity: v.impact === 'critical' || v.impact === 'serious' ? 'high' : 'low',
            url: target,
            step_index: currentStep,
            detail: `${v.id}: ${v.description}`,
          });
        }
        const maxTotalLayoutFindings = 60;
        const perViewportCap = Math.max(
          1,
          Math.min(20, Math.floor(maxTotalLayoutFindings / Math.max(1, viewports.length))),
        );
        let layoutFindingsAdded = 0;
        try {
        for (const vp of viewports) {
          if (layoutFindingsAdded >= maxTotalLayoutFindings) break;
          let defects = [];
          try {
            await page.setViewportSize({ width: vp.width, height: vp.height });
            await page.waitForTimeout(150);
            const layoutAudit = await runAstaLayoutAudit(page);
            defects = layoutAudit && Array.isArray(layoutAudit.defects) ? layoutAudit.defects : [];
          } catch (auditErr) {
            pushStepFinding({
              category: 'layout_audit_error',
              severity: 'low',
              url: target,
              step_index: currentStep,
              viewport: vp.name,
              theme,
              browser: browserName,
              detail: `[${vp.name}] Layout audit failed: ${String(auditErr).slice(0, 200)}`,
            });
            continue;
          }
          // Round-robin by kind so one noisy kind cannot starve the rest.
          const byKind = new Map();
          for (const d of defects) {
            const k = d.kind || 'layout_defect';
            if (!byKind.has(k)) byKind.set(k, []);
            byKind.get(k).push(d);
          }
          const balanced = [];
          let progressed = true;
          while (balanced.length < perViewportCap && progressed) {
            progressed = false;
            for (const queue of byKind.values()) {
              if (queue.length > 0 && balanced.length < perViewportCap) {
                balanced.push(queue.shift());
                progressed = true;
              }
            }
          }
          for (const d of balanced) {
            if (layoutFindingsAdded >= maxTotalLayoutFindings) break;
            const cat = d.kind === 'horizontal_overflow' ? 'layout_overflow' : d.kind;
            pushStepFinding({
              category: cat,
              severity: d.severity || (cat === 'clipped_text' ? 'low' : 'medium'),
              url: target,
              step_index: currentStep,
              selector: d.selector || null,
              viewport: vp.name,
              theme,
              browser: browserName,
              detail: `[${vp.name}] ${d.detail || d.kind}`.slice(0, 300),
            });
            layoutFindingsAdded += 1;
          }
        }
        } finally {
          try {
            await page.setViewportSize({ width: primaryViewport.width, height: primaryViewport.height });
          } catch (_) {}
        }

        // Bounded click interaction on one visible safe control matching focus if steps remain
        if (currentStep < maxSteps && domCheck.clickableCount > 0) {
          const clickedInfo = await page.evaluate((focusTok) => {
            const btns = Array.from(document.querySelectorAll('button:not([disabled]),[role="button"]'));
            const filtered = btns.filter((el) => {
              const txt = (el.textContent || el.getAttribute('aria-label') || '').trim().toLowerCase();
              if (/delete|remove|destroy|drop|logout|sign out|pay|purchase/.test(txt)) return false;
              const rect = el.getBoundingClientRect();
              return rect.width > 0 && rect.height > 0;
            });
            const pick = (focusTok && filtered.find((el) => (el.textContent || '').toLowerCase().includes(focusTok))) || filtered[0];
            if (!pick) return null;
            const label = (pick.textContent || pick.getAttribute('aria-label') || 'button').trim().slice(0, 60);
            pick.click();
            return label;
          }, focus);
          if (clickedInfo) {
            await page.waitForTimeout(200);
            const postUrl = page.url();
            if (postUrl) enqueueUrl(postUrl, false);
            currentStep += 1;
            steps.push({
              step: currentStep - 1,
              action: 'navigate',
              url: target,
              title,
              status_code: statusCode,
              note: '',
            });
            steps.push({
              step: currentStep,
              action: `click:${clickedInfo}`,
              url: postUrl || target,
              title: await page.title(),
              status_code: statusCode,
              note: '',
            });
          } else {
            steps.push({ step: currentStep, action: 'navigate', url: target, title, status_code: statusCode, note: '' });
          }
        } else {
          steps.push({ step: currentStep, action: 'navigate', url: target, title, status_code: statusCode, note: '' });
        }
      } catch (err) {
        pushStepFinding({
          category: 'nav_error',
          severity: 'high',
          url: target,
          step_index: currentStep,
          detail: String(err).slice(0, 260),
        });
        steps.push({ step: currentStep, action: 'navigate_error', url: target, title: null, status_code: statusCode, note: String(err).slice(0, 120) });
      }

      if (stepFindings.length > 0) {
        const shotName = `explore_step_${currentStep}.png`;
        try {
          await page.screenshot({ path: `/workspace/outputs/${shotName}`, fullPage: false });
          screenshots.push(shotName);
          for (const f of stepFindings) f.screenshot_path = shotName;
        } catch (_) {}
      }
      findings.push(...stepFindings);
    }
  } finally {
    try {
      await context.tracing.stop({ path: '/workspace/outputs/explore_trace.zip' });
    } catch (_) {}
    await browser.close();
  }

  fs.writeFileSync(
    '/workspace/outputs/explore_result.json',
    JSON.stringify(
      {
        steps_executed: currentStep,
        visited_urls: visitedUrls,
        discovered_routes: discoveredRoutes,
        skipped_off_origin: skippedOffOrigin,
        steps,
        findings,
        screenshots,
        trace_file: fs.existsSync('/workspace/outputs/explore_trace.zip') ? 'explore_trace.zip' : null,
      },
      null,
      2,
    ),
    'utf8',
  );
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
""".strip().replace("__ASTA_LAYOUT_AUDIT_SNIPPET__", build_layout_audit_snippet(), 1)


def get_explorations_dir(workspace_path: Path, project_id: str) -> Path:
    """Return `.asta/projects/<id>/explorations` directory."""
    return Path(workspace_path) / ".asta" / "projects" / project_id / "explorations"


def save_exploration_report(workspace_path: Path, project_id: str, report: ExplorationReport) -> Path:
    """Persist an ExplorationReport JSON under `.asta/projects/<id>/explorations/`."""
    exp_dir = get_explorations_dir(workspace_path, project_id)
    exp_dir.mkdir(parents=True, exist_ok=True)
    out = exp_dir / f"{report.explore_id}.json"
    out.write_text(report.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    return out


def list_exploration_reports(workspace_path: Path, project_id: str) -> list[ExplorationReport]:
    """Load saved ExplorationReports sorted newest-first."""
    exp_dir = get_explorations_dir(workspace_path, project_id)
    if not exp_dir.is_dir():
        return []
    reports: list[ExplorationReport] = []
    for path in exp_dir.glob("explore_*.json"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            reports.append(ExplorationReport.model_validate_json(path.read_text(encoding="utf-8")))
        except Exception:
            continue
    reports.sort(key=lambda r: r.explored_at, reverse=True)
    return reports


def load_latest_exploration_report(
    workspace_path: Path, project_id: str
) -> ExplorationReport | None:
    """Return the latest saved ExplorationReport for ``project_id``, or None."""
    items = list_exploration_reports(workspace_path, project_id)
    return items[0] if items else None


def parse_explore_result_bytes(
    raw: bytes,
    *,
    expected_origin: str,
    extra_canaries: Sequence[str] = (),
) -> dict[str, Any]:
    """Redact and validate raw Node explorer JSON, keeping strict origin confinement."""
    redacted_json, _ = SecretRedactor.redact_json_text(
        raw.decode("utf-8", errors="replace"),
        extra_canaries=tuple(extra_canaries),
    )
    data = json.loads(redacted_json)
    if not isinstance(data, dict):
        raise ValueError("Invalid exploratory output JSON object")

    visited = [
        str(u)
        for u in (data.get("visited_urls") or [])
        if isinstance(u, str) and _origin_for_url(u) == expected_origin
    ]
    discovered = [
        str(u)
        for u in (data.get("discovered_routes") or [])
        if isinstance(u, str) and _origin_for_url(u) == expected_origin
    ]
    skipped = [str(u) for u in (data.get("skipped_off_origin") or []) if isinstance(u, str)]

    raw_steps = data.get("steps") or []
    steps: list[ExploreStepRecord] = []
    for idx, item in enumerate(raw_steps, start=1):
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or expected_origin)
        if _origin_for_url(url) != expected_origin:
            continue
        steps.append(
            ExploreStepRecord(
                step=int(item.get("step") or idx),
                action=str(item.get("action") or "navigate")[:120],
                url=url,
                title=str(item["title"])[:200] if item.get("title") is not None else None,
                status_code=int(item["status_code"]) if item.get("status_code") is not None else None,
                note=str(item.get("note") or "")[:240],
            )
        )

    valid_categories = {
        "console_error",
        "page_error",
        "http_4xx",
        "http_5xx",
        "request_failed",
        "broken_asset",
        "layout_overflow",
        "element_overlap",
        "clipped_text",
        "contrast_low",
        "a11y_violation",
        "nav_error",
    }
    valid_sev = {"high", "medium", "low"}
    findings: list[ExploreFinding] = []
    for idx, item in enumerate(data.get("findings") or [], start=1):
        if not isinstance(item, dict):
            continue
        cat = str(item.get("category") or "nav_error")
        if cat not in valid_categories:
            cat = "nav_error"
        sev = str(item.get("severity") or "medium")
        if sev not in valid_sev:
            sev = "medium"
        findings.append(
            ExploreFinding(
                finding_id=f"expf_{idx:03d}",
                category=cat,  # type: ignore[arg-type]
                severity=sev,  # type: ignore[arg-type]
                url=str(item.get("url") or expected_origin)[:300],
                step_index=max(1, int(item.get("step_index") or 1)),
                detail=str(item.get("detail") or cat)[:300],
                status_code=int(item["status_code"]) if item.get("status_code") is not None else None,
                selector=str(item["selector"])[:160] if item.get("selector") else None,
                viewport=str(item["viewport"])[:40] if item.get("viewport") else None,
                theme=str(item["theme"])[:20] if item.get("theme") else None,
                browser=str(item["browser"])[:20] if item.get("browser") else None,
                screenshot_path=str(item["screenshot_path"]) if item.get("screenshot_path") else None,
                expectation_source="defined_universal_check",
            )
        )

    return {
        "steps_executed": int(data.get("steps_executed") or len(steps)),
        "visited_urls": visited,
        "discovered_routes": discovered,
        "skipped_off_origin": skipped,
        "steps": steps,
        "findings": findings,
        "screenshots": [str(s) for s in (data.get("screenshots") or []) if isinstance(s, str)],
        "trace_file": str(data["trace_file"]) if data.get("trace_file") else None,
    }


def _safe_slug(raw: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", raw.lower()).strip("_") or "explore"


def _build_deterministic_playwright_drafts(
    *,
    target_url: str,
    focus: str | None,
    visited_urls: Sequence[str],
    findings: list[ExploreFinding],
    max_files: int,
    viewports: Sequence[dict[str, Any]] | None = None,
) -> list[SynthesizedTestFile]:
    routes = list(dict.fromkeys(visited_urls or [target_url]))[:10]
    routes_json = json.dumps(routes)
    resolved_viewports = (
        list(viewports) if viewports else parse_viewports_list(["mobile", "desktop"])
    )
    viewports_json = json.dumps(resolved_viewports)
    findings_json = json.dumps(
        [{"category": f.category, "url": f.url, "detail": f.detail} for f in findings[:10]]
    )
    focus_label = re.sub(r"[\r\n*`]+", " ", focus or "explored_routes").strip()[:80] or "explored_routes"
    spec_content = (
        "import { test, expect } from '@playwright/test';\n\n"
        f"// Candidate regression tests generated by ASTA explore ({focus_label}, expectation_source=ai_inferred)\n"
        f"const exploredRoutes: string[] = {routes_json};\n"
        f"const targetViewports: Array<{{ name: string; width: number; height: number }}> = {viewports_json};\n"
        f"const observedFindings = {findings_json};\n\n"
        "test('explored routes respond cleanly without uncaught errors', async ({ page }) => {\n"
        "  const errors: string[] = [];\n"
        "  page.on('pageerror', (err) => errors.push(String(err)));\n"
        "  for (const routeUrl of exploredRoutes) {\n"
        "    const resp = await page.goto(routeUrl, { waitUntil: 'domcontentloaded' });\n"
        "    expect(resp).not.toBeNull();\n"
        "    if (resp) {\n"
        "      expect(resp.status()).toBeLessThan(500);\n"
        "    }\n"
        "    for (const vp of targetViewports) {\n"
        "      await page.setViewportSize({ width: vp.width, height: vp.height });\n"
        "      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2);\n"
        "      expect(overflow, `Horizontal overflow at ${vp.name} (${vp.width}x${vp.height})`).toBe(false);\n"
        "    }\n"
        "  }\n"
        "  expect(errors).toEqual([]);\n"
        "});\n\n"
        "test('captured exploration findings summary check', async () => {\n"
        "  expect(exploredRoutes.length).toBeGreaterThan(0);\n"
        "  expect(Array.isArray(observedFindings)).toBe(true);\n"
        "});\n"
    )
    slug = _safe_slug(focus_label)[:24]
    return [
        SynthesizedTestFile(
            filename=f"tests/e2e/test_explore_{slug}.spec.ts",
            stack="playwright",
            test_type="ui",
            content=spec_content,
        )
    ][:max_files]


class ExploratoryBrowserAgent:
    """Runs bounded exploratory browser sessions in DockerSandbox and drafts Playwright specs."""

    def __init__(
        self,
        workspace_path: Path,
        *,
        sandbox_factory: Callable[..., DockerSandbox] | None = None,
        worker_image: str = PLAYWRIGHT_IMAGE,
    ) -> None:
        self.workspace_path = Path(workspace_path)
        self.sandbox_factory = sandbox_factory
        self.worker_image = worker_image

    def explore(
        self,
        *,
        project: Project,
        config: ExploreConfig,
        llm_client: Any = None,
        ai_enabled: bool = False,
        confirm_remote_cb: Callable[[Any], bool] | None = None,
    ) -> ExplorationReport:
        """Execute bounded Docker Playwright exploration and emit signed candidate drafts."""
        started = time.monotonic()
        explore_id = f"explore_{uuid.uuid4().hex[:12]}"
        normalized_url = normalize_black_box_url(config.target_url)
        origin = _origin_for_url(normalized_url)
        initial_tokens = int(getattr(llm_client, "tokens_used", 0) or 0)
        audit = AuditFacade(self.workspace_path / ".asta" / "asta.db")

        canaries: list[str] = []
        storage_state_json: str | None = None
        if config.storage_state_ref:
            cred_mgr = CredentialInjectionManager(self.workspace_path / ".asta" / "asta.db", audit)
            material = cred_mgr.bootstrap_storage_state(
                check_id=explore_id,
                run_id=explore_id,
                worker_id="exploratory_agent",
                reference_value=config.storage_state_ref,
                target=normalized_url,
                configured_allowed_targets=[normalized_url, *config.allowed_hosts],
            )
            if material is None:
                return ExplorationReport(
                    explore_id=explore_id,
                    project_id=project.id,
                    target_url=normalized_url,
                    origin=origin,
                    outcome=ExploreOutcome.BLOCKED,
                    max_steps=config.max_steps,
                    focus=config.focus,
                    duration_seconds=round(time.monotonic() - started, 3),
                    message="Exploration storage_state credential is unavailable or unauthorized.",
                )
            storage_state_json = material.json_payload
            canaries.extend(material.secret_canaries)

        # Optional pre-navigation AI prioritization (strictly same-origin advisory)
        priority_paths: list[str] = []
        if ai_enabled and llm_client is not None:
            from asta.adapters.playwright_crawler import load_page_contexts
            from asta.ai.provider import AITask

            stored_pages = load_page_contexts(self.workspace_path, project.id)
            spec_hint = build_explore_guidance_prompts(
                target_url=normalized_url,
                focus=config.focus,
                discovered_routes=[p.url for p in stored_pages],
                page_contexts=stored_pages,
            )
            try:
                res_hint = llm_client.generate_structured(
                    task=AITask.EXPLORE_VISION,
                    system_prompt=spec_hint.system_prompt,
                    user_prompt=spec_hint.user_prompt,
                    response_model=ExploreGuidancePayload,
                    untrusted_context=spec_hint.untrusted_context,
                    extra_canaries=canaries,
                    confirm_remote_cb=confirm_remote_cb,
                )
                if isinstance(res_hint.parsed, ExploreGuidancePayload):
                    for candidate in res_hint.parsed.priority_paths:
                        if candidate.startswith(("//", "/\\")):
                            continue
                        if candidate.startswith("/"):
                            joined = origin + candidate
                            if _origin_for_url(joined) == origin:
                                priority_paths.append(joined)
                        elif _origin_for_url(candidate) == origin:
                            priority_paths.append(candidate)
            except Exception as exc:
                logger.warning("AI explore guidance skipped (%s); using deterministic BFS.", exc)

        runner = WorkerRunner(
            self.workspace_path,
            sandbox_factory=self.sandbox_factory,
            worker_image=DockerSandbox.DEFAULT_IMAGE,
        )
        sidecar_container = None
        sidecar_net_name: str | None = None
        proxy_tuple = None
        proxy_url: str | None = None
        pw_net_name: str | None = None

        try:
            if config.sidecar and config.sidecar.get("enabled"):
                sidecar_container, sidecar_net_name, health_url = runner._start_sidecar(
                    run_id=explore_id,
                    worker_id="explore_sidecar",
                    source_path=Path(project.source_path).resolve(),
                    sidecar_config=config.sidecar,
                )
                runner._sidecar_container = sidecar_container
                try:
                    runner._wait_for_sidecar_health(health_url, timeout=60)
                finally:
                    runner._sidecar_container = None

            if self.sandbox_factory is None:
                proxy_tuple = runner._start_playwright_egress_proxy(
                    run_id=explore_id,
                    attempt_id=explore_id,
                    network_cfg={
                        "allowed_targets": [origin],
                        "allowed_hosts": list(config.allowed_hosts),
                        "allow_private_targets": config.allow_private_targets,
                        "allow_loopback_targets": config.allow_loopback_targets,
                    },
                    shared_network_name=sidecar_net_name,
                )
                _, pw_net_name, _, _, proxy_url, _ = proxy_tuple
        except Exception as exc:
            if sidecar_container or sidecar_net_name:
                runner._cleanup_sidecar(sidecar_container, sidecar_net_name or "")
            return ExplorationReport(
                explore_id=explore_id,
                project_id=project.id,
                target_url=normalized_url,
                origin=origin,
                outcome=ExploreOutcome.DOCKER_UNAVAILABLE,
                max_steps=config.max_steps,
                focus=config.focus,
                duration_seconds=round(time.monotonic() - started, 3),
                message=f"Docker Playwright environment unavailable: {exc}",
            )

        env_vars: dict[str, str] = {}
        if proxy_url:
            env_vars["HTTP_PROXY"] = proxy_url
            env_vars["HTTPS_PROXY"] = proxy_url

        artifacts_root = self.workspace_path / ".asta" / "artifacts" / "worker_scratch"
        sandbox = (
            self.sandbox_factory(
                run_id=explore_id,
                image=self.worker_image,
                shared_network_name=pw_net_name or sidecar_net_name,
                extra_allowed_env_keys={"HTTP_PROXY", "HTTPS_PROXY"},
            )
            if self.sandbox_factory is not None
            else DockerSandbox(
                image=self.worker_image,
                artifact_dir=artifacts_root,
                pull_policy="never",
                labels={"asta.run_id": explore_id},
                shared_network_name=pw_net_name or sidecar_net_name,
                extra_allowed_env_keys={"HTTP_PROXY", "HTTPS_PROXY"},
                secret_canaries=tuple(canaries),
            )
        )

        raw_result: bytes | None = None
        exec_timed_out = False
        exec_stderr = ""
        captured_artifacts: list[str] = []
        captured_trace: str | None = None
        explore_art_dir = get_explorations_dir(self.workspace_path, project.id) / explore_id / "artifacts"
        parsed_viewports = parse_viewports_list(config.viewports)
        parsed_browser = parse_browsers_list([config.browser])[0]

        try:
            if not sandbox.is_available:
                return ExplorationReport(
                    explore_id=explore_id,
                    project_id=project.id,
                    target_url=normalized_url,
                    origin=origin,
                    outcome=ExploreOutcome.DOCKER_UNAVAILABLE,
                    max_steps=config.max_steps,
                    focus=config.focus,
                    duration_seconds=round(time.monotonic() - started, 3),
                    message=(
                        f"Playwright worker image '{self.worker_image}' or Docker daemon is unavailable."
                    ),
                )

            req = ExecutionRequest(
                command=["node", "/workspace/outputs/asta_explore.mjs"],
                workdir="/workspace/outputs",
                env=env_vars,
                resource_limits=ResourceLimits(
                    cpu_cores=2.0,
                    memory_mb=2048,
                    disk_mb=512,
                    max_processes=256,
                    wall_clock_seconds=config.max_wall_clock_seconds,
                    output_mb=10,
                ),
                network_policy=NetworkPolicy(
                    enabled=True,
                    allowed_hosts=[origin, *list(config.allowed_hosts)],
                    allow_dns=True,
                    scoped_api_egress=True,
                    allow_loopback_targets=config.allow_loopback_targets,
                ),
                mounts=[],
                timeout_seconds=config.max_wall_clock_seconds,
            )
            sandbox.prepare(req)
            assert sandbox.scratch_dir is not None
            (sandbox.scratch_dir / "asta_explore.mjs").write_text(
                _NODE_EXPLORE_SCRIPT, encoding="utf-8"
            )
            cfg_payload: dict[str, Any] = {
                "target_url": normalized_url,
                "max_steps": config.max_steps,
                "focus": config.focus,
                "priority_paths": priority_paths[:10],
                "viewports": parsed_viewports,
                "browser": parsed_browser,
            }
            if storage_state_json is not None:
                write_private_file(sandbox.scratch_dir / STORAGE_STATE_FILENAME, storage_state_json)
                cfg_payload["storage_state_path"] = f"/workspace/outputs/{STORAGE_STATE_FILENAME}"
            (sandbox.scratch_dir / "explore_config.json").write_text(
                json.dumps(cfg_payload, indent=2), encoding="utf-8"
            )

            exec_res = sandbox.execute(req)
            exec_timed_out = bool(exec_res.timed_out)
            exec_stderr = exec_res.stderr or ""
            try:
                raw_result = sandbox.read_output_file("explore_result.json", max_bytes=4 * 1024 * 1024)
            except ValueError as exc:
                raw_result = None
                exec_stderr = f"explore_result.json rejected: {exc}"
            if sandbox.scratch_dir is not None:
                max_png_bytes = 5 * 1024 * 1024
                max_trace_bytes = 25 * 1024 * 1024
                max_screenshots = 30
                max_total_bytes = 50 * 1024 * 1024
                total_saved_bytes = 0
                explore_art_dir.mkdir(parents=True, exist_ok=True)
                for png in sorted(sandbox.scratch_dir.glob("explore_step_*.png")):
                    if len(captured_artifacts) >= max_screenshots:
                        break
                    if png.is_symlink() or not png.is_file():
                        continue
                    try:
                        raw_png = sandbox.read_output_file(png.name, max_bytes=max_png_bytes)
                    except ValueError:
                        continue
                    if raw_png is None or total_saved_bytes + len(raw_png) > max_total_bytes:
                        continue
                    if canaries and contains_any_canary(raw_png, canaries):
                        continue
                    dest_png = explore_art_dir / png.name
                    dest_png.write_bytes(raw_png)
                    total_saved_bytes += len(raw_png)
                    captured_artifacts.append(str(dest_png))
                try:
                    trace_bytes = sandbox.read_output_file(
                        "explore_trace.zip", max_bytes=max_trace_bytes
                    )
                except ValueError:
                    trace_bytes = None
                if (
                    trace_bytes is not None
                    and total_saved_bytes + len(trace_bytes) <= max_total_bytes
                    and not (canaries and contains_any_canary(trace_bytes, canaries))
                ):
                    trace_dest = explore_art_dir / "explore_trace.zip"
                    trace_dest.write_bytes(trace_bytes)
                    total_saved_bytes += len(trace_bytes)
                    captured_trace = str(trace_dest)
        finally:
            if getattr(sandbox, "scratch_dir", None):
                ss_cleanup = sandbox.scratch_dir / STORAGE_STATE_FILENAME
                if ss_cleanup.exists():
                    ss_cleanup.unlink(missing_ok=True)
            sandbox.cleanup()
            if proxy_tuple is not None:
                proxy_container, _, internal_net, egress_net, _, proxy_sb = proxy_tuple
                for obj in (proxy_container, internal_net, egress_net):
                    if obj is not None:
                        if hasattr(obj, "kill"):
                            try:
                                obj.kill()
                            except Exception:
                                pass
                        try:
                            obj.remove(force=True) if hasattr(obj, "kill") else obj.remove()
                        except Exception:
                            pass
                proxy_sb.cleanup()
            if sidecar_container or sidecar_net_name:
                runner._cleanup_sidecar(sidecar_container, sidecar_net_name or "")

        if not raw_result:
            redacted_stderr, _ = SecretRedactor.redact_text(
                exec_stderr[:200], extra_canaries=canaries
            )
            return ExplorationReport(
                explore_id=explore_id,
                project_id=project.id,
                target_url=normalized_url,
                origin=origin,
                outcome=ExploreOutcome.TIMED_OUT if exec_timed_out else ExploreOutcome.BLOCKED,
                max_steps=config.max_steps,
                focus=config.focus,
                trace_file=captured_trace,
                screenshots=captured_artifacts,
                duration_seconds=round(time.monotonic() - started, 3),
                message=f"Exploratory Playwright worker produced no result ({redacted_stderr}).",
            )

        parsed = parse_explore_result_bytes(
            raw_result, expected_origin=origin, extra_canaries=canaries
        )
        findings: list[ExploreFinding] = list(parsed["findings"])
        for f in findings:
            if f.screenshot_path:
                cand = explore_art_dir / Path(f.screenshot_path).name
                f.screenshot_path = str(cand) if cand.is_file() else None
            f.trace_path = captured_trace

        # Synthesize signed Playwright regression drafts into .asta/drafts/<explore_id>/
        draft_files, used_ai_drafts = self._synthesize_playwright_drafts(
            target_url=normalized_url,
            allowed_targets=[normalized_url, *config.allowed_hosts],
            focus=config.focus,
            visited_urls=parsed["visited_urls"],
            findings=findings,
            max_files=config.max_files,
            viewports=parsed_viewports,
            llm_client=llm_client,
            ai_enabled=ai_enabled,
            confirm_remote_cb=confirm_remote_cb,
            extra_canaries=canaries,
        )

        if config.output_dir is not None:
            bundle_dir = Path(config.output_dir).resolve()
        elif getattr(project, "intake_mode", "local") == "black_box":
            bundle_dir = self.workspace_path / ".asta" / "projects" / project.id / "drafts" / explore_id
        else:
            bundle_dir = Path(project.source_path).resolve() / ".asta" / "drafts" / explore_id

        manifest_entries: list[DraftFileEntry] = []
        default_scheme = urlsplit(normalized_url).scheme or "https"
        allowed_scopes = [
            normalized_url,
            origin,
            *(
                f"{default_scheme}://{h}"
                for h in config.allowed_hosts
                if "://" not in h
            ),
        ]
        for df in draft_files:
            scrubbed, _ = SecretRedactor.redact_text(df.content, extra_canaries=canaries)
            ok, assertions, _errs = validate_generated_draft(
                df.filename,
                scrubbed,
                stack="playwright",
                allowed_targets=allowed_scopes,
                is_ai_generated=used_ai_drafts,
            )
            if not ok:
                continue
            rel = df.filename.replace("\\", "/").strip()
            target_path = (bundle_dir / rel).resolve()
            if not target_path.is_relative_to(bundle_dir.resolve()):
                continue
            bundle_dir.mkdir(parents=True, exist_ok=True)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(scrubbed, encoding="utf-8", newline="\n")
            manifest_entries.append(
                DraftFileEntry(
                    path=rel,
                    sha256=self._sha256_bytes(scrubbed.encode("utf-8")),
                    size_bytes=len(scrubbed.encode("utf-8")),
                    stack="playwright",
                    test_type="ui",
                    assertion_count=assertions,
                    validated=True,
                )
            )

        bundle_sha = ""
        if manifest_entries:
            all_hashes, bundle_sha = compute_draft_dir_hashes(bundle_dir)
            manifest = DraftManifest(
                project_id=project.id,
                plan_hash=explore_id,
                generator_mode="ai_draft" if used_ai_drafts else "deterministic_fallback",
                focus=config.focus,
                files=manifest_entries,
                all_file_hashes=all_hashes,
                bundle_sha256=bundle_sha,
            )
            (bundle_dir / DRAFT_MANIFEST_FILENAME).write_text(
                manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
            )

        used_tokens = max(0, int(getattr(llm_client, "tokens_used", 0) or 0) - initial_tokens)
        report = ExplorationReport(
            explore_id=explore_id,
            project_id=project.id,
            target_url=normalized_url,
            origin=origin,
            outcome=ExploreOutcome.TIMED_OUT if exec_timed_out else ExploreOutcome.COMPLETED,
            max_steps=config.max_steps,
            steps_executed=parsed["steps_executed"],
            focus=config.focus,
            visited_urls=parsed["visited_urls"],
            discovered_routes=parsed["discovered_routes"],
            skipped_off_origin=parsed["skipped_off_origin"],
            steps=parsed["steps"],
            findings=findings,
            screenshots=captured_artifacts,
            trace_file=captured_trace,
            draft_dir=str(bundle_dir) if manifest_entries else None,
            draft_bundle_sha256=bundle_sha or None,
            draft_files=[e.path for e in manifest_entries],
            duration_seconds=round(time.monotonic() - started, 3),
            tokens_used=used_tokens,
            message=(
                f"Explored {len(parsed['visited_urls'])} route(s) in {parsed['steps_executed']} step(s); "
                f"recorded {len(findings)} advisory finding(s) and {len(manifest_entries)} candidate Playwright draft(s)."
            ),
        )
        save_exploration_report(self.workspace_path, project.id, report)

        audit.logger.log_event(
            event_type=AuditEventType.AI_MODEL_INVOKED if used_tokens > 0 else AuditEventType.ARTIFACT_CREATED,
            severity=AuditSeverity.WARNING if findings else AuditSeverity.INFO,
            actor_type=AuditActorType.AI_PROVIDER if used_tokens > 0 else AuditActorType.SYSTEM,
            actor_id="exploratory_browser_agent",
            actor_source="asta.ai.explorer",
            entity_type="exploration",
            entity_id=project.id,
            action="explore_target",
            reason=report.message,
            outcome=report.outcome.value,
            metadata={
                "explore_id": explore_id,
                "steps_executed": report.steps_executed,
                "findings_count": len(findings),
                "draft_dir": report.draft_dir,
            },
        )
        return report

    @staticmethod
    def _sha256_bytes(raw: bytes) -> str:
        import hashlib

        return hashlib.sha256(raw).hexdigest()

    def _synthesize_playwright_drafts(
        self,
        *,
        target_url: str,
        allowed_targets: Sequence[str],
        focus: str | None,
        visited_urls: Sequence[str],
        findings: list[ExploreFinding],
        max_files: int,
        viewports: Sequence[dict[str, Any]] | None = None,
        llm_client: Any,
        ai_enabled: bool,
        confirm_remote_cb: Callable[[Any], bool] | None,
        extra_canaries: Sequence[str] = (),
    ) -> tuple[list[SynthesizedTestFile], bool]:
        if ai_enabled and llm_client is not None:
            from asta.ai.provider import AITask

            spec = build_explore_draft_prompts(
                target_url=target_url,
                focus=focus,
                max_files=max_files,
                visited_urls=visited_urls,
                findings=[f.model_dump() for f in findings],
            )
            try:
                res = llm_client.generate_structured(
                    task=AITask.DRAFT_CODE,
                    system_prompt=spec.system_prompt,
                    user_prompt=spec.user_prompt,
                    response_model=SynthesizedDraftPayload,
                    untrusted_context=spec.untrusted_context,
                    extra_canaries=extra_canaries,
                    confirm_remote_cb=confirm_remote_cb,
                )
                valid_ai_files: list[SynthesizedTestFile] = []
                origin = _origin_for_url(target_url)
                default_scheme = urlsplit(target_url).scheme or "https"
                allowed = [
                    target_url,
                    origin,
                    *(
                        t if "://" in t else f"{default_scheme}://{t}"
                        for t in allowed_targets
                    ),
                ]
                for item in res.parsed.files[:max_files]:
                    ok, _, _ = validate_generated_draft(
                        item.filename,
                        item.content,
                        stack="playwright",
                        allowed_targets=allowed,
                        is_ai_generated=True,
                    )
                    if ok and item.filename.endswith((".spec.ts", ".spec.js", ".spec.mjs")):
                        valid_ai_files.append(item)
                if valid_ai_files:
                    return valid_ai_files, True
            except Exception as exc:
                logger.warning("AI explore draft synthesis skipped (%s); using deterministic drafts.", exc)

        return (
            _build_deterministic_playwright_drafts(
                target_url=target_url,
                focus=focus,
                visited_urls=visited_urls,
                findings=findings,
                max_files=max_files,
                viewports=viewports,
            ),
            False,
        )


__all__ = [
    "PLAYWRIGHT_IMAGE",
    "ExploreOutcome",
    "ExploreFinding",
    "ExploreStepRecord",
    "ExploreConfig",
    "ExplorationReport",
    "ExploratoryBrowserAgent",
    "get_explorations_dir",
    "save_exploration_report",
    "list_exploration_reports",
    "load_latest_exploration_report",
    "parse_explore_result_bytes",
]
