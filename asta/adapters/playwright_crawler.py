"""Sandboxed Playwright DOM, form, ARIA, and route crawler (ASTA-224, ADR-040).

Runs strictly inside the isolated ``asta-worker-playwright:1.1`` container routed
through ASTA's allowlisted HTTP/CONNECT egress proxy, enforcing strict same-origin
navigation, secret redaction, and bounded BFS limits.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from asta.audit import AuditFacade, SecretRedactor
from asta.context_extractor import PageContext, PageFormField, PageFormInfo
from asta.credentials import CredentialInjectionManager
from asta.models import normalize_black_box_url
from asta.worker.auth_session import STORAGE_STATE_FILENAME, write_private_file
from asta.worker.docker_sandbox import DockerSandbox
from asta.worker.runner import WorkerRunner
from asta.worker.sandbox import ExecutionRequest, NetworkPolicy, ResourceLimits

PLAYWRIGHT_IMAGE = "asta-worker-playwright:1.1"
logger = logging.getLogger(__name__)

_NODE_CRAWLER_SCRIPT = r"""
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

async function main() {
  const cfgPath = '/workspace/outputs/crawl_config.json';
  const outPath = '/workspace/outputs/crawl_result.json';
  const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
  const startUrl = cfg.target_url;
  const maxPages = Math.max(1, Math.min(50, Number(cfg.max_pages || 15)));
  const maxDepth = Math.max(0, Math.min(4, Number(cfg.max_depth || 2)));
  const storageStatePath = cfg.storage_state_path || null;

  const { chromium } = loadPlaywright();
  const launchArgs = ['--disable-dev-shm-usage'];
  const launchOpts = { headless: true, args: launchArgs };
  if (process.env.HTTP_PROXY || process.env.HTTPS_PROXY) {
    launchOpts.proxy = { server: process.env.HTTPS_PROXY || process.env.HTTP_PROXY };
    launchArgs.push('--proxy-bypass-list=<-loopback>');
  }
  const browser = await chromium.launch(launchOpts);
  const ctxOpts = { ignoreHTTPSErrors: true };
  if (storageStatePath && fs.existsSync(storageStatePath)) {
    ctxOpts.storageState = storageStatePath;
  }
  const context = await browser.newContext(ctxOpts);
  const startOrigin = new URL(startUrl).origin;
  const visited = new Set();
  const queue = [{ url: startUrl, depth: 0 }];
  const pages = [];

  try {
    while (queue.length > 0 && pages.length < maxPages) {
      const item = queue.shift();
      let parsed;
      try {
        parsed = new URL(item.url);
      } catch (_) {
        continue;
      }
      if (parsed.origin !== startOrigin) continue;
      parsed.hash = '';
      const normUrl = parsed.toString();
      if (visited.has(normUrl)) continue;
      visited.add(normUrl);

      const page = await context.newPage();
      const consoleErrors = [];
      page.on('pageerror', (err) => consoleErrors.push(String(err).slice(0, 240)));
      page.on('console', (msg) => {
        if (msg.type() === 'error') consoleErrors.push(msg.text().slice(0, 240));
      });

      let statusCode = null;
      try {
        const resp = await page.goto(normUrl, { waitUntil: 'domcontentloaded', timeout: 15000 });
        statusCode = resp ? resp.status() : null;
        const snapshot = await page.evaluate(() => {
          const title = document.title || null;
          const links = Array.from(document.querySelectorAll('a[href]'))
            .map((a) => a.href)
            .filter(Boolean)
            .slice(0, 80);
          const forms = Array.from(document.querySelectorAll('form')).slice(0, 20).map((form) => {
            const fields = Array.from(form.querySelectorAll('input,select,textarea')).slice(0, 40).map((el) => {
              const id = el.getAttribute('id');
              const labelEl = id ? document.querySelector(`label[for="${CSS.escape(id)}"]`) : el.closest('label');
              return {
                name: el.getAttribute('name') || null,
                input_type: (el.getAttribute('type') || el.tagName.toLowerCase() || 'text').toLowerCase(),
                label: labelEl ? labelEl.textContent.trim().slice(0, 80) : null,
                placeholder: (el.getAttribute('placeholder') || '').slice(0, 80) || null,
                required: Boolean(el.required || el.hasAttribute('required')),
                aria_label: el.getAttribute('aria-label') || null,
              };
            });
            const submit = form.querySelector('button[type="submit"],input[type="submit"],button');
            return {
              action: form.getAttribute('action') || null,
              method: (form.getAttribute('method') || 'GET').toUpperCase(),
              fields,
              submit_text: submit ? (submit.textContent || submit.value || '').trim().slice(0, 60) : null,
            };
          });
          const interactive = Array.from(document.querySelectorAll('button,a,[role="button"],[role="link"]'))
            .slice(0, 40)
            .map((el) => ({
              tag: el.tagName.toLowerCase(),
              role: el.getAttribute('role') || '',
              text: (el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 80),
            }));
          const landmarks = Array.from(document.querySelectorAll('main,nav,header,footer,[role="main"],[role="navigation"]'))
            .map((el) => el.getAttribute('role') || el.tagName.toLowerCase())
            .slice(0, 25);
          const ariaIssues = [];
          if (!document.querySelector('main,[role="main"]')) {
            ariaIssues.push('Missing <main> or [role="main"] landmark');
          }
          document.querySelectorAll('img:not([alt])').forEach(() => ariaIssues.push('Image missing alt attribute'));
          document.querySelectorAll('input, select, textarea').forEach((inp) => {
            const t = (inp.getAttribute('type') || '').toLowerCase();
            if (t === 'hidden' || t === 'submit' || t === 'button' || t === 'reset') return;
            const aria = (inp.getAttribute('aria-label') || inp.getAttribute('aria-labelledby') || '').trim();
            if (aria) return;
            const id = inp.getAttribute('id');
            const hasLabel = id && document.querySelector(`label[for="${CSS.escape(id)}"]`);
            if (!hasLabel && !inp.closest('label')) {
              ariaIssues.push(`Form control missing accessible label: ${inp.getAttribute('name') || inp.getAttribute('type') || inp.tagName.toLowerCase()}`);
            }
          });
          return {
            title,
            links,
            forms,
            interactive,
            landmarks: Array.from(new Set(landmarks)),
            ariaIssues: ariaIssues.slice(0, 25),
          };
        });

        const sameOriginLinks = [];
        for (const href of snapshot.links) {
          try {
            const u = new URL(href);
            if (u.origin === startOrigin) {
              u.hash = '';
              const clean = u.toString();
              if (!sameOriginLinks.includes(clean)) sameOriginLinks.push(clean);
              if (item.depth + 1 <= maxDepth && !visited.has(clean)) {
                queue.push({ url: clean, depth: item.depth + 1 });
              }
            }
          } catch (_) {}
        }

        pages.push({
          url: normUrl,
          title: snapshot.title,
          status_code: statusCode,
          routes_discovered: sameOriginLinks.slice(0, 40),
          forms: snapshot.forms,
          interactive_elements: snapshot.interactive,
          aria_landmarks: snapshot.landmarks,
          aria_issues: snapshot.ariaIssues,
          console_errors: consoleErrors.slice(0, 20),
        });
      } catch (err) {
        pages.push({
          url: normUrl,
          title: null,
          status_code: statusCode,
          routes_discovered: [],
          forms: [],
          interactive_elements: [],
          aria_landmarks: [],
          aria_issues: [],
          console_errors: [String(err).slice(0, 240)],
        });
      } finally {
        await page.close();
      }
    }
  } finally {
    await context.close();
    await browser.close();
  }
  fs.writeFileSync(outPath, JSON.stringify({ pages }, null, 2), 'utf8');
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
""".strip()


class BlackBoxCrawlConfig(BaseModel):
    """Bounded configuration for sandboxed Playwright black-box crawling."""

    model_config = ConfigDict(extra="forbid")

    target_url: str
    max_pages: int = Field(default=15, ge=1, le=50)
    max_depth: int = Field(default=2, ge=0, le=4)
    timeout_seconds: int = Field(default=60, ge=10, le=240)
    allow_private_targets: bool = False
    allow_loopback_targets: bool = False
    allowed_hosts: list[str] = Field(default_factory=list)
    storage_state_ref: str | None = None


def _origin_for_url(url: str) -> str:
    parsed = urlsplit(url)
    host = f"[{parsed.hostname.lower()}]" if parsed.hostname and ":" in parsed.hostname else (parsed.hostname or "").lower()
    default_port = 443 if parsed.scheme == "https" else 80
    if parsed.port and parsed.port != default_port:
        return f"{parsed.scheme}://{host}:{parsed.port}"
    return f"{parsed.scheme}://{host}"


def crawl_failure_warning(pages: list[Any]) -> str | None:
    """Human-accurate warning for failed crawled pages.

    A 502 here comes from ASTA's egress proxy when the upstream target
    refuses the connection (e.g. dev server bound to IPv6 ::1 while the
    target is 127.0.0.1) — report unreachable, not "HTTP 502" as if the
    app itself answered (manual-testing bug).
    """
    failed = [p for p in pages if p.status_code is None or p.status_code >= 500]
    if not failed:
        return None
    sample = failed[0]
    hint = f" ({sample.console_errors[0]})" if sample.console_errors else ""
    if sample.status_code == 502 or sample.status_code is None:
        return (
            f"{len(failed)}/{len(pages)} crawled page(s) unreachable: target did not "
            f"accept the connection (egress proxy HTTP {sample.status_code or 'error'}). "
            f"Check the server is running and bound to the target host/port "
            f"(e.g. Vite: npm run dev -- --host 127.0.0.1){hint}."
        )
    return f"{len(failed)}/{len(pages)} crawled page(s) failed with HTTP {sample.status_code}{hint}."


def parse_crawl_result_bytes(raw: bytes, *, extra_canaries: list[str] | tuple[str, ...] = ()) -> list[PageContext]:
    """Validate and redact raw crawler JSON into typed PageContext records."""
    redacted_json, _ = SecretRedactor.redact_json_text(
        raw.decode("utf-8"), extra_canaries=extra_canaries
    )
    payload = json.loads(redacted_json)
    raw_pages = payload.get("pages") if isinstance(payload, dict) else []
    pages: list[PageContext] = []
    for item in raw_pages:
        if not isinstance(item, dict):
            continue
        forms: list[PageFormInfo] = []
        for form in item.get("forms") or []:
            if not isinstance(form, dict):
                continue
            fields = [
                PageFormField(**f) for f in (form.get("fields") or []) if isinstance(f, dict)
            ]
            forms.append(
                PageFormInfo(
                    action=form.get("action"),
                    method=str(form.get("method") or "GET"),
                    fields=fields,
                    submit_text=form.get("submit_text"),
                )
            )
        pages.append(
            PageContext(
                url=str(item.get("url") or ""),
                title=item.get("title"),
                status_code=item.get("status_code"),
                routes_discovered=list(item.get("routes_discovered") or []),
                forms=forms,
                interactive_elements=list(item.get("interactive_elements") or []),
                aria_landmarks=list(item.get("aria_landmarks") or []),
                aria_issues=list(item.get("aria_issues") or []),
                console_errors=list(item.get("console_errors") or []),
                **({"captured_at": str(item["captured_at"])} if item.get("captured_at") else {}),
            )
        )
    return pages


def save_page_contexts(workspace_path: Path, project_id: str, pages: list[PageContext]) -> Path:
    """Persist redacted PageContext discoveries under .asta/projects/<id>/context/."""
    target_dir = Path(workspace_path) / ".asta" / "projects" / project_id / "context"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "page_contexts.json"
    payload = [p.model_dump() for p in pages]
    target.write_text(json.dumps({"schema_version": "1.0", "pages": payload}, indent=2), encoding="utf-8")
    return target


def load_page_contexts(workspace_path: Path, project_id: str) -> list[PageContext]:
    """Load previously persisted PageContext records for a project without overwriting timestamps."""
    target = Path(workspace_path) / ".asta" / "projects" / project_id / "context" / "page_contexts.json"
    if not target.is_file():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    raw_pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(raw_pages, list):
        return []
    return parse_crawl_result_bytes(json.dumps({"pages": raw_pages}).encode("utf-8"))


def collect_black_box_urls(
    workspace_path: Path, project_id: str, target_url: str | None, *, max_urls: int = 25
) -> list[str]:
    """Return deduplicated target URL plus same-origin crawled page URLs."""
    urls: list[str] = []
    seen: set[str] = set()
    origin: str | None = None
    if target_url:
        norm_root = normalize_black_box_url(target_url)
        origin = _origin_for_url(norm_root)
        urls.append(norm_root)
        seen.add(norm_root.rstrip("/"))
    for page in load_page_contexts(workspace_path, project_id):
        if len(urls) >= max_urls:
            break
        raw = str(page.url or "").strip()
        if not raw:
            continue
        try:
            norm = normalize_black_box_url(raw)
        except ValueError:
            continue
        if origin is not None and _origin_for_url(norm) != origin:
            continue
        key = norm.rstrip("/")
        if key not in seen:
            seen.add(key)
            urls.append(norm)
    return urls


def get_workspace_specs_dir(workspace_path: Path, project_id: str) -> Path:
    """Return workspace directory storing manual/codegen Playwright specs for a project."""
    return Path(workspace_path) / ".asta" / "projects" / project_id / "specs"


def list_workspace_playwright_specs(workspace_path: Path, project_id: str) -> tuple[list[str], str | None]:
    """Return sorted workspace spec filenames and combined SHA-256 digest."""
    import hashlib

    specs_dir = get_workspace_specs_dir(workspace_path, project_id)
    if not specs_dir.is_dir():
        return [], None
    names = sorted(
        p.name
        for p in specs_dir.iterdir()
        if p.is_file() and p.name.endswith((".spec.ts", ".spec.js", ".spec.mjs"))
    )
    if not names:
        return [], None
    hasher = hashlib.sha256()
    for name in names:
        hasher.update(name.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update((specs_dir / name).read_bytes())
        hasher.update(b"\x00")
    return names, hasher.hexdigest()


def import_workspace_playwright_specs(
    workspace_path: Path, project_id: str, spec_files: list[Path] | tuple[Path, ...]
) -> list[str]:
    """Validate and copy user/codegen Playwright specs into .asta/projects/<id>/specs/."""
    import shutil

    MAX_SPEC_FILE_BYTES = 512 * 1024
    specs_dir = get_workspace_specs_dir(workspace_path, project_id)
    specs_dir.mkdir(parents=True, exist_ok=True)
    imported: list[str] = []
    for raw_path in spec_files:
        src = Path(raw_path).resolve()
        if not src.is_file():
            raise ValueError(f"Spec file not found: {raw_path}")
        if not src.name.endswith((".spec.ts", ".spec.js", ".spec.mjs")):
            raise ValueError(
                f"Playwright spec '{src.name}' must end with .spec.ts, .spec.js, or .spec.mjs."
            )
        if "/" in src.name or "\\" in src.name or ".." in src.name:
            raise ValueError(f"Unsafe Playwright spec filename: {src.name!r}")
        if src.stat().st_size == 0 or src.stat().st_size > MAX_SPEC_FILE_BYTES:
            raise ValueError(f"Playwright spec '{src.name}' must be 1 byte..512 KiB.")
        dest = specs_dir / src.name
        shutil.copyfile(src, dest)
        imported.append(src.name)
    return imported


def prepare_black_box_plan_inputs(
    workspace_path: Path, project: Any, target_url: str | None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build deterministic inspection facts and execution config for black-box/workspace Playwright."""
    ws_specs, ws_specs_hash = list_workspace_playwright_specs(workspace_path, project.id)
    bb_urls = collect_black_box_urls(workspace_path, project.id, target_url)
    bb_facts: list[dict[str, Any]] = []
    if getattr(project, "intake_mode", "local") == "black_box" and target_url:
        bb_facts.append(
            {
                "category": "intake",
                "name": "black_box_url",
                "value": target_url,
                "evidence": bb_urls,
            }
        )
    if ws_specs:
        bb_facts.append(
            {
                "category": "playwright_blackbox",
                "name": "workspace_specs",
                "value": str(len(ws_specs)),
                "evidence": list(ws_specs),
            }
        )
    return bb_facts, {
        "urls": bb_urls,
        "workspace_specs": ws_specs,
        "workspace_specs_sha256": ws_specs_hash,
    }


def crawl_black_box_target(
    *,
    workspace_path: Path,
    project_id: str,
    config: BlackBoxCrawlConfig,
    sandbox_factory: Callable[..., DockerSandbox] | None = None,
    worker_image: str = PLAYWRIGHT_IMAGE,
) -> list[PageContext]:
    """Crawl an authorized web URL strictly inside an isolated Playwright DockerSandbox."""
    normalized_url = normalize_black_box_url(config.target_url)
    origin = _origin_for_url(normalized_url)
    run_id = f"crawl_{uuid.uuid4().hex[:10]}"
    attempt_id = f"att_{uuid.uuid4().hex[:10]}"
    artifacts_root = Path(workspace_path) / ".asta" / "artifacts" / "worker_scratch"

    canaries: list[str] = []
    storage_state_json: str | None = None
    if config.storage_state_ref:
        db_path = Path(workspace_path) / ".asta" / "asta.db"
        audit = AuditFacade(db_path)
        cred_mgr = CredentialInjectionManager(db_path, audit)
        material = cred_mgr.bootstrap_storage_state(
            check_id="black_box_crawl",
            run_id=run_id,
            worker_id="playwright_crawler",
            reference_value=config.storage_state_ref,
            target=normalized_url,
        )
        if material is None:
            raise RuntimeError(
                "Black-box crawl storage_state credential is unavailable or unauthorized for this target."
            )
        storage_state_json = material.json_payload
        canaries.extend(material.secret_canaries)

    runner = WorkerRunner(workspace_path, sandbox_factory=sandbox_factory, worker_image=DockerSandbox.DEFAULT_IMAGE)
    proxy_tuple = None
    proxy_url = None
    pw_net_name = None
    if sandbox_factory is None:
        proxy_tuple = runner._start_playwright_egress_proxy(
            run_id=run_id,
            attempt_id=attempt_id,
            network_cfg={
                "allowed_targets": [origin],
                "allowed_hosts": list(config.allowed_hosts),
                "allow_private_targets": config.allow_private_targets,
                "allow_loopback_targets": config.allow_loopback_targets,
            },
        )
        _, pw_net_name, _, _, proxy_url, _ = proxy_tuple

    env_vars: dict[str, str] = {}
    if proxy_url:
        env_vars["HTTP_PROXY"] = proxy_url
        env_vars["HTTPS_PROXY"] = proxy_url

    sandbox = (
        sandbox_factory(
            run_id=run_id,
            image=worker_image,
            shared_network_name=pw_net_name,
            extra_allowed_env_keys={"HTTP_PROXY", "HTTPS_PROXY"},
        )
        if sandbox_factory is not None
        else DockerSandbox(
            image=worker_image,
            artifact_dir=artifacts_root,
            pull_policy="never",
            labels={"asta.run_id": run_id},
            shared_network_name=pw_net_name,
            extra_allowed_env_keys={"HTTP_PROXY", "HTTPS_PROXY"},
        )
    )

    try:
        if not sandbox.is_available:
            raise RuntimeError(
                f"Playwright crawler image '{worker_image}' or Docker daemon is unavailable."
            )
        req = ExecutionRequest(
            command=["node", "/workspace/outputs/asta_crawl.mjs"],
            workdir="/workspace/outputs",
            env=env_vars,
            resource_limits=ResourceLimits(
                cpu_cores=2.0,
                memory_mb=2048,
                disk_mb=512,
                max_processes=256,
                wall_clock_seconds=config.timeout_seconds,
                output_mb=5,
            ),
            network_policy=NetworkPolicy(
                enabled=True,
                allowed_hosts=[origin, *list(config.allowed_hosts)],
                allow_dns=True,
                scoped_api_egress=True,
                allow_loopback_targets=config.allow_loopback_targets,
            ),
            mounts=[],
            timeout_seconds=config.timeout_seconds,
        )
        sandbox.prepare(req)
        assert sandbox.scratch_dir is not None
        (sandbox.scratch_dir / "asta_crawl.mjs").write_text(_NODE_CRAWLER_SCRIPT, encoding="utf-8")
        cfg_payload: dict[str, Any] = {
            "target_url": normalized_url,
            "max_pages": config.max_pages,
            "max_depth": config.max_depth,
        }
        if storage_state_json is not None:
            ss_path = sandbox.scratch_dir / STORAGE_STATE_FILENAME
            write_private_file(ss_path, storage_state_json)
            cfg_payload["storage_state_path"] = "/workspace/outputs/" + STORAGE_STATE_FILENAME
        (sandbox.scratch_dir / "crawl_config.json").write_text(
            json.dumps(cfg_payload, indent=2), encoding="utf-8"
        )

        result = sandbox.execute(req)
        raw_bytes = sandbox.read_output_file("crawl_result.json", max_bytes=4 * 1024 * 1024)
        if not raw_bytes:
            raise RuntimeError(
                f"Playwright crawler produced no output (exit_code={result.exit_code}): {result.stderr[:300]}"
            )
        pages = parse_crawl_result_bytes(raw_bytes, extra_canaries=canaries)
        save_page_contexts(workspace_path, project_id, pages)
        return pages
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
                        except Exception as exc:
                            logger.warning("Playwright crawl proxy container kill failed: %s", exc)
                    try:
                        obj.remove(force=True) if hasattr(obj, "kill") else obj.remove()
                    except Exception as exc:
                        logger.warning("Playwright crawl resource cleanup failed: %s", exc)
            proxy_sb.cleanup()
