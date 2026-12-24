"""Sandboxed black-box Playwright UI & accessibility execution helpers.

Runs inside ``asta-worker-playwright:1.1`` using Node + Chromium routed through
ASTA's allowlisted HTTP/CONNECT egress proxy, writing canonical JUnit XML,
axe-core JSON evidence, worker_meta.json, and failure screenshots under
``/workspace/outputs``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from asta.visual_diff import make_snapshot_key
from asta.worker.layout_audit import (
    DEFAULT_THEMES,
    DEFAULT_VIEWPORTS,
    RESPONSIVE_DEFECT_KINDS,
    build_layout_audit_snippet,
)

BLACKBOX_WORKER_ARGV = ["node", "/workspace/outputs/asta_blackbox_audit.mjs"]

_NODE_BLACKBOX_AUDIT_SCRIPT_TEMPLATE = r"""
import fs from 'fs';
import path from 'path';
import { execFileSync } from 'child_process';
import { createRequire } from 'module';

const requireGlobal = createRequire('/usr/lib/node_modules/_asta_anchor.js');
const requireLocal = createRequire(import.meta.url);
function resolveFirst(candidates) {
  for (const cand of candidates) {
    for (const req of [requireGlobal, requireLocal]) {
      try { return req.resolve(cand); } catch (_) {}
    }
  }
  return null;
}
function loadPlaywright() {
  for (const cand of ['playwright', '@playwright/test']) {
    for (const req of [requireGlobal, requireLocal]) {
      try { return req(cand); } catch (_) {}
    }
  }
  throw new Error('Playwright module is not installed in container');
}

function escapeXml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function unescapeXml(str) {
  return String(str ?? '')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&amp;/g, '&');
}

function parseXmlAttr(attrs, name) {
  const m = new RegExp(`${name}=(?:"([^"]*)"|'([^']*)')`).exec(attrs);
  return unescapeXml(m ? (m[1] !== undefined ? m[1] : m[2]) : '');
}

function parseJunitTestCases(xmlText) {
  const parsed = [];
  const tcRe = /<testcase\b([^>]*?)(?:\/>|>([\s\S]*?)<\/testcase>)/g;
  let m;
  while ((m = tcRe.exec(xmlText)) !== null) {
    const attrs = m[1] || '';
    const body = m[2] || '';
    const classname = parseXmlAttr(attrs, 'classname') || 'black_box_specs';
    const name = parseXmlAttr(attrs, 'name') || 'unnamed_spec';
    const rawTime = Number(parseXmlAttr(attrs, 'time') || 0);
    const time = Number.isFinite(rawTime) ? rawTime.toFixed(3) : '0.000';
    let failure = null;
    let skipped = false;
    const failMatch = /<(failure|error)\b([^>]*)>([\s\S]*?)<\/\1>/.exec(body) || /<(failure|error)\b([^>]*)\/>/.exec(body);
    if (failMatch) {
      const fAttrs = failMatch[2] || '';
      const fBody = unescapeXml((failMatch[3] || '').trim());
      const fMsg = parseXmlAttr(fAttrs, 'message');
      if (fMsg && fBody && fBody !== fMsg) {
        failure = `${fMsg}\n${fBody}`;
      } else {
        failure = fBody || fMsg || `${failMatch[1]} reported in imported Playwright spec`;
      }
    } else if (/<skipped\b/.test(body)) {
      skipped = true;
    }
    parsed.push({ classname, name, time, failure, skipped });
  }
  return parsed;
}

const SUPPORTED_BROWSERS = ['chromium', 'firefox', 'webkit'];
const DEFAULT_VIEWPORTS = [
  { name: 'mobile', width: 390, height: 844 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'desktop', width: 1280, height: 720 },
];
const DEFAULT_THEMES = ['light', 'dark'];

/*__ASTA_LAYOUT_AUDIT_SNIPPET__*/

function resolveBrowserName(rawBrowser) {
  if (rawBrowser === undefined || rawBrowser === null || String(rawBrowser).trim() === '') {
    return 'chromium';
  }
  const normalized = String(rawBrowser).trim().toLowerCase();
  if (!SUPPORTED_BROWSERS.includes(normalized)) {
    throw new Error(`Unsupported browser engine '${normalized}'; expected one of ${SUPPORTED_BROWSERS.join(', ')}`);
  }
  return normalized;
}

function buildEngineLaunchOptions(browserName, proxyServer) {
  const opts = { headless: true };
  if (browserName === 'chromium') {
    opts.args = proxyServer
      ? ['--disable-dev-shm-usage', '--proxy-bypass-list=<-loopback>']
      : ['--disable-dev-shm-usage'];
  } else if (browserName === 'firefox') {
    if (proxyServer) {
      opts.firefoxUserPrefs = {
        'network.proxy.allow_hijacking_localhost': true,
        'network.proxy.no_proxies_on': '',
      };
    }
  }
  if (proxyServer) {
    opts.proxy = { server: proxyServer };
  }
  return opts;
}

function buildSpecLaunchOptions(browserName, proxyServer) {
  if (browserName === 'chromium') {
    return {
      args: proxyServer
        ? ['--disable-dev-shm-usage', '--proxy-bypass-list=<-loopback>']
        : ['--disable-dev-shm-usage'],
    };
  }
  if (browserName === 'firefox' && proxyServer) {
    return {
      firefoxUserPrefs: {
        'network.proxy.allow_hijacking_localhost': true,
        'network.proxy.no_proxies_on': '',
      },
    };
  }
  return {};
}

function mergeWorkerMeta(metaPath, updates) {
  let existing = {};
  try {
    if (fs.existsSync(metaPath)) {
      const parsed = JSON.parse(fs.readFileSync(metaPath, 'utf8'));
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        existing = parsed;
      }
    }
  } catch (_) {
    existing = {};
  }
  const merged = { ...existing, ...updates };
  fs.writeFileSync(metaPath, JSON.stringify(merged, null, 2), 'utf8');
  return merged;
}

function safeFileSegment(raw, fallback) {
  const cleaned = String(raw || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^[-_]+|[-_]+$/g, '');
  return cleaned || fallback;
}

function makeFallbackSpecUrlConfig(cfg, proxyServer, storageStatePath, extraHeaders) {
  const specsDir = '/workspace/outputs/bb_specs';
  const baseUrl = cfg.target_url;
  const browserName = resolveBrowserName(cfg.browser);
  const specLaunchOptions = buildSpecLaunchOptions(browserName, proxyServer);
  const storageLine = storageStatePath ? `storageState: ${JSON.stringify(storageStatePath)},` : '';
  const extraHeadersLine = extraHeaders && Object.keys(extraHeaders).length > 0
    ? `extraHTTPHeaders: ${JSON.stringify(extraHeaders)},`
    : '';
  const proxyLine = proxyServer ? `proxy: { server: ${JSON.stringify(proxyServer)} },` : '';
  const configText = `
module.exports = {
  testDir: ${JSON.stringify(specsDir)},
  timeout: ${Math.max(10000, Number(cfg.timeout_seconds || 60) * 1000)},
  outputDir: '/workspace/outputs/pw_spec_output', // separate: Playwright cleans outputDir; sweep evidence lives in pw_artifacts
  reporter: [['junit', { outputFile: '/workspace/outputs/specs_junit.xml' }]],
  use: {
    browserName: ${JSON.stringify(browserName)},
    baseURL: ${JSON.stringify(baseUrl)},
    ignoreHTTPSErrors: ${cfg.ignore_https_errors === true ? 'true' : 'false'},
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    ${storageLine}
    ${extraHeadersLine}
    ${proxyLine}
    launchOptions: ${JSON.stringify(specLaunchOptions)}
  },
};
`;
  const cfgFile = '/workspace/outputs/bb_playwright.config.cjs';
  fs.writeFileSync(cfgFile, configText, 'utf8');
  return cfgFile;
}

async function runDeterministicWcagAudit(page) {
  // Prefer official axe-core when available in container/node_modules
  const axeModulePath = resolveFirst(['axe-core', '/usr/lib/node_modules/axe-core', '/usr/local/lib/node_modules/axe-core']);
  if (axeModulePath) {
    try {
      const axeSource = fs.readFileSync(axeModulePath, 'utf8');
      await page.addScriptTag({ content: axeSource });
      const res = await page.evaluate(async () => await window.axe.run());
      if (res && Array.isArray(res.violations)) {
        return res.violations;
      }
    } catch (_) {}
  }

  // Deterministic built-in Chromium DOM & ARIA accessibility audit fallback
  return await page.evaluate(() => {
    const violations = [];
    const add = (id, impact, description, targetSel, count) => {
      if (count > 0) {
        violations.push({
          id,
          impact,
          description,
          helpUrl: `https://dequeuniversity.com/rules/axe/4.10/${id}`,
          nodes: [{ target: [targetSel] }],
          nodeCount: count,
        });
      }
    };

    const lang = (document.documentElement.getAttribute('lang') || '').trim();
    if (!lang) {
      add('html-has-lang', 'serious', 'Document root <html> must have a non-empty lang attribute', 'html', 1);
    }
    const title = (document.title || '').trim();
    if (!title) {
      add('document-title', 'serious', 'Document must have a non-empty <title> element', 'head > title', 1);
    }
    const missingAlt = Array.from(document.querySelectorAll('img')).filter((img) => !img.hasAttribute('alt'));
    add('image-alt', 'critical', 'Images must have an alt attribute', 'img', missingAlt.length);

    const unlabeledInputs = Array.from(document.querySelectorAll('input, select, textarea')).filter((el) => {
      const t = (el.getAttribute('type') || '').toLowerCase();
      if (t === 'hidden' || t === 'submit' || t === 'button' || t === 'reset') return false;
      const aria = (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || '').trim();
      if (aria) return false;
      const id = el.getAttribute('id');
      if (id && document.querySelector(`label[for="${CSS.escape(id)}"]`)) return false;
      if (el.closest('label')) return false;
      return true;
    });
    add('label', 'critical', 'Form controls must have an associated label or aria-label', 'input,select,textarea', unlabeledInputs.length);

    const unnamedButtons = Array.from(document.querySelectorAll('button')).filter((btn) => {
      const txt = (btn.textContent || '').trim();
      const aria = (btn.getAttribute('aria-label') || btn.getAttribute('aria-labelledby') || btn.getAttribute('title') || '').trim();
      return !txt && !aria;
    });
    add('button-name', 'critical', 'Buttons must have discernible text', 'button', unnamedButtons.length);

    const badTabIndex = Array.from(document.querySelectorAll('[tabindex]')).filter((el) => {
      const v = Number(el.getAttribute('tabindex'));
      return Number.isFinite(v) && v > 0;
    });
    add('tabindex', 'serious', 'Avoid positive tabindex values greater than 0', '[tabindex]', badTabIndex.length);

    return violations;
  });
}

async function main() {
  const cfgPath = '/workspace/outputs/blackbox_input.json';
  const outXmlPath = '/workspace/outputs/junit.xml';
  const metaPath = '/workspace/outputs/worker_meta.json';
  const artifactsDir = '/workspace/outputs/pw_artifacts';
  fs.mkdirSync(artifactsDir, { recursive: true });

  const cfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
  const browserName = resolveBrowserName(cfg.browser);
  const urls = Array.isArray(cfg.urls) && cfg.urls.length > 0 ? cfg.urls : [cfg.target_url];
  const responsiveEnabled = Boolean(cfg.responsive);
  const visualEnabled = Boolean(cfg.visual);
  const multiSweepEnabled = responsiveEnabled || visualEnabled;
  const viewports = Array.isArray(cfg.viewports) && cfg.viewports.length > 0
    ? cfg.viewports
    : DEFAULT_VIEWPORTS;
  const themes = Array.isArray(cfg.themes) && cfg.themes.length > 0
    ? cfg.themes.map((t) => String(t).trim().toLowerCase()).filter(Boolean)
    : DEFAULT_THEMES;
  const enabledChecks = Array.isArray(cfg.responsive_checks)
    ? cfg.responsive_checks
    : undefined;
  const snapshotKeys = (cfg.snapshot_keys && typeof cfg.snapshot_keys === 'object')
    ? cfg.snapshot_keys
    : {};
  const proxyServer = process.env.HTTPS_PROXY || process.env.HTTP_PROXY || null;
  const _underOutputs = (p) => typeof p === 'string' && (p === '/workspace/outputs' || p.startsWith('/workspace/outputs/')) && !p.includes('..');
  const storageStatePath = cfg.storage_state_path && _underOutputs(cfg.storage_state_path) && fs.existsSync(cfg.storage_state_path)
    ? cfg.storage_state_path
    : null;

  let playwrightVersion = '>=1.40.0';
  try {
    const pkgPath = resolveFirst(['playwright/package.json', '@playwright/test/package.json']);
    if (pkgPath) {
      const pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf8'));
      if (pkg && pkg.version) playwrightVersion = String(pkg.version);
    }
  } catch (_) {}
  mergeWorkerMeta(metaPath, {
    playwright_version: playwrightVersion,
    browser_engine: browserName,
  });

  const pw = loadPlaywright();
  const browserType = pw[browserName];
  const pwRequest = pw.request;
  if (!browserType || typeof browserType.launch !== 'function') {
    throw new Error(`Playwright browser engine '${browserName}' is unavailable in container`);
  }
  let extraHeaders = {};
  if (cfg.auth_headers_path && _underOutputs(cfg.auth_headers_path) && fs.existsSync(cfg.auth_headers_path)) {
    const authPayload = JSON.parse(fs.readFileSync(cfg.auth_headers_path, 'utf8'));
    try { fs.unlinkSync(cfg.auth_headers_path); } catch (_) {}
    if (authPayload && authPayload.mode === 'header_token' && authPayload.headers) {
      extraHeaders = { ...authPayload.headers };
    } else if (authPayload && authPayload.mode === 'token_exchange') {
      const origin = new URL(cfg.target_url).origin;
      const rawLoginPath = String(authPayload.login_path || '/auth/login');
      if (rawLoginPath.startsWith('//') || rawLoginPath.startsWith('\\\\') || /^[a-z][a-z0-9+.-]*:/i.test(rawLoginPath)) {
        throw new Error('token_exchange login_path must be a same-origin absolute path');
      }
      const loginPath = rawLoginPath.startsWith('/') ? rawLoginPath : `/${rawLoginPath}`;
      const apiCtxOpts = { baseURL: origin, ignoreHTTPSErrors: cfg.ignore_https_errors === true };
      if (proxyServer) apiCtxOpts.proxy = { server: proxyServer };
      const apiCtx = await pwRequest.newContext(apiCtxOpts);
      try {
        const resp = await apiCtx.post(loginPath, {
          data: { credential: authPayload.credential },
          headers: { 'Content-Type': 'application/json' },
          timeout: 10000,
        });
        if (!resp.ok()) {
          throw new Error(`token_exchange failed with HTTP ${resp.status()}`);
        }
        const tokenField = String(authPayload.token_field || 'access_token');
        let tokenVal = '';
        try {
          const bodyJson = await resp.json();
          if (bodyJson && bodyJson[tokenField]) tokenVal = String(bodyJson[tokenField]);
        } catch (_) {}
        if (!tokenVal) {
          const setCookie = resp.headers()['set-cookie'] || '';
          const escapedField = tokenField.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
          const m = new RegExp(`(?:^|[,;\\s])${escapedField}=([^;]+)`).exec(setCookie);
          if (m) tokenVal = m[1];
        }
        if (!tokenVal) {
          throw new Error(`token_exchange response missing '${tokenField}'`);
        }
        const hdrName = String(authPayload.header || 'Authorization');
        const prefix = authPayload.prefix !== undefined && authPayload.prefix !== null ? String(authPayload.prefix) : 'Bearer ';
        extraHeaders[hdrName] = `${prefix}${tokenVal}`;
      } finally {
        await apiCtx.dispose();
      }
    }
  }

  const launchOpts = buildEngineLaunchOptions(browserName, proxyServer);

  const testCases = [];
  const allAxeViolations = [];
  const seenViolations = new Set();
  const layoutAuditEntries = [];
  let browserVersion = '';

  const browser = await browserType.launch(launchOpts);
  try {
    browserVersion = typeof browser.version === 'function' ? String(browser.version()) : '';
    mergeWorkerMeta(metaPath, {
      playwright_version: playwrightVersion,
      browser_engine: browserName,
      browser_version: browserVersion,
    });
    const ctxOpts = { ignoreHTTPSErrors: cfg.ignore_https_errors === true };
    if (storageStatePath) ctxOpts.storageState = storageStatePath;
    if (Object.keys(extraHeaders).length > 0) ctxOpts.extraHTTPHeaders = extraHeaders;
    const context = await browser.newContext(ctxOpts);

    for (let idx = 0; idx < urls.length; idx++) {
      const targetUrl = String(urls[idx]);
      const start = Date.now();
      const page = await context.newPage();
      const pageErrors = [];
      const consoleErrors = [];
      const serverErrors = [];
      const targetOrigin = new URL(targetUrl).origin;

      page.on('pageerror', (err) => pageErrors.push(String(err).slice(0, 300)));
      page.on('console', (msg) => {
        if (msg.type() === 'error') consoleErrors.push(msg.text().slice(0, 300));
      });
      page.on('response', (resp) => {
        try {
          const u = new URL(resp.url());
          if (u.origin === targetOrigin && resp.status() >= 500) {
            serverErrors.push(`${resp.status()} ${u.pathname}`);
          }
        } catch (_) {}
      });

      let status = 0;
      let navError = null;
      let bodyLen = 0;
      let brokenImgs = 0;
      try {
        const resp = await page.goto(targetUrl, { waitUntil: 'networkidle', timeout: 20000 }).catch(
          async () => await page.goto(targetUrl, { waitUntil: 'domcontentloaded', timeout: 20000 })
        );
        status = resp ? resp.status() : 0;
        const domHealth = await page.evaluate(() => {
          const textLen = (document.body ? document.body.innerText || '' : '').trim().length;
          const broken = Array.from(document.querySelectorAll('img')).filter(
            (img) => img.complete && img.naturalWidth === 0
          ).length;
          return { textLen, broken };
        });
        bodyLen = domHealth.textLen;
        brokenImgs = domHealth.broken;

        if (cfg.accessibility) {
          const vlist = await runDeterministicWcagAudit(page);
          for (const v of vlist) {
            const key = `${v.id}|${(v.nodes?.[0]?.target || []).join(',')}`;
            if (!seenViolations.has(key)) {
              seenViolations.add(key);
              allAxeViolations.push(v);
            }
          }
        }
      } catch (err) {
        navError = String(err).slice(0, 300);
      }

      const problems = [];
      if (navError) problems.push(`Navigation error: ${navError}`);
      if (!navError && (status === 0 || status >= 400)) problems.push(`Unexpected HTTP status ${status}`);
      if (pageErrors.length > 0) problems.push(`Uncaught pageerror: ${pageErrors.slice(0, 3).join('; ')}`);
      if (consoleErrors.length > 0) problems.push(`Console errors: ${consoleErrors.slice(0, 3).join('; ')}`);
      if (serverErrors.length > 0) problems.push(`Same-origin 5xx responses: ${serverErrors.slice(0, 3).join(', ')}`);
      if (brokenImgs > 0) problems.push(`Broken image elements: ${brokenImgs}`);
      if (!navError && bodyLen === 0) problems.push('Rendered document body text is empty');

      if (problems.length > 0) {
        try {
          await page.screenshot({ path: path.join(artifactsDir, `failure_${idx + 1}.png`), fullPage: true });
        } catch (_) {}
      }

      const elapsed = ((Date.now() - start) / 1000).toFixed(3);
      testCases.push({
        classname: 'black_box_web',
        name: `route_health_and_dom [${targetUrl}]`,
        time: elapsed,
        failure: problems.length > 0 ? problems.join(' | ') : null,
      });

      if (multiSweepEnabled) {
        const snapshotKey = snapshotKeys[targetUrl]
          ? String(snapshotKeys[targetUrl])
          : safeFileSegment(targetUrl, `url_${idx + 1}`);
        for (const vp of viewports) {
          const vpWidth = Number(vp.width || 1280);
          const vpHeight = Number(vp.height || 720);
          const vpLabel = String(vp.name || `${vpWidth}x${vpHeight}`);
          const safeVpLabel = safeFileSegment(vpLabel, `${vpWidth}x${vpHeight}`);
          for (const theme of themes) {
            const safeTheme = safeFileSegment(theme, 'light');
            const filename = visualEnabled
              ? `visual__${snapshotKey}__${browserName}__${safeVpLabel}__${safeTheme}.png`
              : null;
            if (navError) {
              layoutAuditEntries.push({
                url: targetUrl,
                snapshot_key: snapshotKey,
                browser: browserName,
                viewport: vpLabel,
                width: vpWidth,
                height: vpHeight,
                theme,
                filename,
                dom_fingerprint: [],
                defects: [],
                capture_error: navError,
              });
              continue;
            }
            const sweepStart = Date.now();
            let defects = [];
            let domFingerprint = [];
            let captureError = null;
            let auditError = null;
            try {
              await page.setViewportSize({ width: vpWidth, height: vpHeight });
              await page.emulateMedia({ colorScheme: theme });
              await page.evaluate(
                () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))
              );
              const auditRes = await runAstaLayoutAudit(
                page,
                responsiveEnabled ? enabledChecks : []
              );
              defects = Array.isArray(auditRes && auditRes.defects) ? auditRes.defects : [];
              domFingerprint = Array.isArray(auditRes && auditRes.domFingerprint)
                ? auditRes.domFingerprint
                : [];
            } catch (err) {
              auditError = String(err).slice(0, 300);
              captureError = auditError;
            }
            if (visualEnabled && filename && !captureError) {
              try {
                await page.screenshot({ path: path.join(artifactsDir, filename), fullPage: true });
              } catch (err) {
                captureError = String(err).slice(0, 300);
              }
            }
            const entry = {
              url: targetUrl,
              snapshot_key: snapshotKey,
              browser: browserName,
              viewport: vpLabel,
              width: vpWidth,
              height: vpHeight,
              theme,
              filename,
              dom_fingerprint: domFingerprint,
              defects,
            };
            if (captureError) {
              entry.capture_error = captureError;
            }
            layoutAuditEntries.push(entry);

            if (responsiveEnabled) {
              let failureMsg = null;
              if (auditError) {
                failureMsg = `Responsive layout audit error: ${auditError}`;
              } else if (defects.length > 0) {
                const details = defects
                  .slice(0, 5)
                  .map((d) => `${d.kind || 'layout_defect'} (${d.selector || 'unknown'})`)
                  .join('; ');
                failureMsg = `Responsive layout defects: ${details}`;
              }
              testCases.push({
                classname: 'black_box_responsive',
                name: `responsive_layout [${targetUrl}] (${vpLabel}, ${theme})`,
                time: ((Date.now() - sweepStart) / 1000).toFixed(3),
                failure: failureMsg,
              });
            }
          }
        }
      }

      await page.close();
    }
    await context.close();
  } finally {
    await browser.close();
  }

  // Execute imported workspace *.spec.ts/*.spec.js files when present and @playwright/test is installed
  if (Array.isArray(cfg.workspace_specs) && cfg.workspace_specs.length > 0 && !fs.existsSync('/workspace/outputs/bb_specs')) {
    testCases.push({
      classname: 'black_box_specs',
      name: `workspace_playwright_specs (${cfg.workspace_specs.length} file(s))`,
      time: '0.000',
      failure: 'Imported Playwright specs were configured but bb_specs staging is missing',
    });
  }
  if (Array.isArray(cfg.workspace_specs) && cfg.workspace_specs.length > 0 && fs.existsSync('/workspace/outputs/bb_specs')) {
    const startSpec = Date.now();
    const specsXmlPath = '/workspace/outputs/specs_junit.xml';
    try { fs.unlinkSync(specsXmlPath); } catch (_) {}
    const cfgFile = makeFallbackSpecUrlConfig(cfg, proxyServer, storageStatePath, extraHeaders);
    const pwArgs = ['--no-install', 'playwright', 'test', '--config', cfgFile];
    if (cfg.shard) {
      pwArgs.push('--shard', String(cfg.shard));
    }
    let specErr = null;
    try {
      execFileSync('npx', pwArgs, {
        cwd: '/workspace/outputs',
        stdio: 'pipe',
        timeout: Math.max(10000, Number(cfg.timeout_seconds || 60) * 1000),
      });
    } catch (err) {
      specErr = err;
    }

    try { fs.unlinkSync(cfgFile); } catch (_) {}
    let mergedCases = [];
    if (fs.existsSync(specsXmlPath)) {
      try {
        mergedCases = parseJunitTestCases(fs.readFileSync(specsXmlPath, 'utf8'));
      } catch (_) {
        mergedCases = [];
      }
    }
    if (mergedCases.length > 0) {
      for (const tc of mergedCases) {
        testCases.push(tc);
      }
    } else if (specErr) {
      const msg = String((specErr.stderr || specErr.stdout || specErr.message || specErr)).trim();
      testCases.push({
        classname: 'black_box_specs',
        name: `workspace_playwright_specs (${cfg.workspace_specs.length} file(s))`,
        time: ((Date.now() - startSpec) / 1000).toFixed(3),
        failure: `Imported Playwright specs failed: ${msg}`,
      });
    } else {
      testCases.push({
        classname: 'black_box_specs',
        name: `workspace_playwright_specs (${cfg.workspace_specs.length} file(s))`,
        time: ((Date.now() - startSpec) / 1000).toFixed(3),
        failure: null,
      });
    }
  }

  if (cfg.accessibility) {
    fs.writeFileSync(
      path.join(artifactsDir, 'axe_results.json'),
      JSON.stringify({ violations: allAxeViolations }, null, 2),
      'utf8'
    );
  }

  if (multiSweepEnabled) {
    fs.writeFileSync(
      path.join(artifactsDir, 'layout_audit.json'),
      JSON.stringify(
        {
          browser: browserName,
          browser_version: browserVersion,
          responsive: responsiveEnabled,
          visual: visualEnabled,
          entries: layoutAuditEntries,
        },
        null,
        2
      ),
      'utf8'
    );
  }

  const failures = testCases.filter((tc) => tc.failure !== null).length;
  const skippedCount = testCases.filter((tc) => tc.skipped).length;
  const totalTime = testCases.reduce((acc, tc) => acc + Number(tc.time || 0), 0).toFixed(3);
  const casesXml = testCases
    .map((tc) => {
      if (tc.skipped) {
        return (
          `    <testcase classname="${escapeXml(tc.classname)}" name="${escapeXml(tc.name)}" time="${tc.time}">\n` +
          `      <skipped />\n` +
          `    </testcase>`
        );
      }
      if (tc.failure === null) {
        return `    <testcase classname="${escapeXml(tc.classname)}" name="${escapeXml(tc.name)}" time="${tc.time}" />`;
      }
      return (
        `    <testcase classname="${escapeXml(tc.classname)}" name="${escapeXml(tc.name)}" time="${tc.time}">\n` +
        `      <failure message="${escapeXml(tc.failure)}">${escapeXml(tc.failure)}</failure>\n` +
        `    </testcase>`
      );
    })
    .join('\n');

  const junitXml =
    `<?xml version="1.0" encoding="UTF-8"?>\n` +
    `<testsuites>\n` +
    `  <testsuite name="black_box_web" tests="${testCases.length}" failures="${failures}" errors="0" skipped="${skippedCount}" time="${totalTime}">\n` +
    `${casesXml}\n` +
    `  </testsuite>\n` +
    `</testsuites>\n`;
  fs.writeFileSync(outXmlPath, junitXml, 'utf8');
  process.exit(failures > 0 ? 1 : 0);
}

main().catch((err) => {
  const msg = escapeXml(String(err && err.stack ? err.stack : err));
  fs.writeFileSync(
    '/workspace/outputs/junit.xml',
    `<?xml version="1.0" encoding="UTF-8"?>\n<testsuites><testsuite name="black_box_web" tests="1" failures="0" errors="1" skipped="0"><testcase classname="black_box_web" name="worker_startup" time="0"><error message="${msg}">${msg}</error></testcase></testsuite></testsuites>\n`,
    'utf8'
  );
  process.exit(2);
});
"""


_NODE_BLACKBOX_AUDIT_SCRIPT = _NODE_BLACKBOX_AUDIT_SCRIPT_TEMPLATE.replace(
    "/*__ASTA_LAYOUT_AUDIT_SNIPPET__*/",
    build_layout_audit_snippet(),
)


def stage_black_box_web_inputs(
    *,
    scratch_dir: Path,
    workspace_path: Path,
    project_id: str,
    spec: dict[str, Any],
    storage_state_container_path: str | None = None,
    auth_headers_container_path: str | None = None,
) -> None:
    """Write script, blackbox_input.json, and hash-verified workspace/draft specs into outputs scratch."""
    from asta.draft_manifest import load_and_verify_draft_dir

    workspace_specs = list(spec.get("workspace_specs") or [])
    expected_specs_hash = spec.get("workspace_specs_sha256")
    specs_dest_dir = scratch_dir / "bb_specs"
    combined_specs: list[str] = []

    if workspace_specs:
        import hashlib

        specs_src_dir = Path(workspace_path) / ".asta" / "projects" / project_id / "specs"
        specs_dest_dir.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        for rel_name in sorted(workspace_specs):
            if "/" in rel_name or "\\" in rel_name or ".." in rel_name:
                raise ValueError(f"Unsafe workspace spec filename: {rel_name!r}")
            src_file = specs_src_dir / rel_name
            if not src_file.is_file():
                raise ValueError(
                    f"Bound workspace spec '{rel_name}' is missing; regenerate plan."
                )
            raw = src_file.read_bytes()
            hasher.update(rel_name.encode("utf-8"))
            hasher.update(b"\x00")
            hasher.update(raw)
            hasher.update(b"\x00")
            shutil.copyfile(src_file, specs_dest_dir / rel_name)
            combined_specs.append(rel_name)
        if expected_specs_hash and hasher.hexdigest() != expected_specs_hash:
            raise ValueError(
                "Imported workspace Playwright spec hash differs from approved plan; regenerate plan."
            )

    draft_specs = list(spec.get("draft_specs") or [])
    if draft_specs:
        draft_dir_raw = spec.get("draft_dir")
        if not draft_dir_raw:
            raise ValueError("draft_specs configured without draft_dir; regenerate plan.")
        draft_root = Path(str(draft_dir_raw))
        load_and_verify_draft_dir(
            draft_root,
            expected_hashes=spec.get("draft_file_hashes"),
            expected_bundle_sha256=spec.get("draft_bundle_sha256"),
        )
        draft_dest_root = (specs_dest_dir / "__drafts__").resolve()
        draft_dest_root.mkdir(parents=True, exist_ok=True)
        resolved_draft_root = draft_root.resolve()
        for rel_name in sorted(draft_specs):
            if (
                not rel_name
                or rel_name.startswith("/")
                or "\\" in rel_name
                or ".." in Path(rel_name).parts
            ):
                raise ValueError(f"Unsafe draft spec path: {rel_name!r}")
            src_file = (resolved_draft_root / rel_name).resolve()
            if not src_file.is_relative_to(resolved_draft_root) or not src_file.is_file():
                raise ValueError(
                    f"Bound draft Playwright spec '{rel_name}' is missing; regenerate plan."
                )
            dest_file = (draft_dest_root / rel_name).resolve()
            if not dest_file.is_relative_to(draft_dest_root):
                raise ValueError(f"Draft spec staging path traversal rejected: {rel_name!r}")
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, dest_file)
            combined_specs.append(f"__drafts__/{rel_name}")

    net_cfg = spec.get("network_policy") or {}
    urls = list(
        spec.get("black_box_urls")
        or ([spec.get("target_url")] if spec.get("target_url") else [])
    )
    default_viewports = [
        {"name": name, "width": width, "height": height}
        for name, (width, height) in DEFAULT_VIEWPORTS.items()
    ]
    raw_viewports = spec.get("viewports")
    viewports = (
        [dict(vp) for vp in raw_viewports]
        if isinstance(raw_viewports, list) and raw_viewports
        else default_viewports
    )
    raw_themes = spec.get("themes")
    themes = (
        [str(t) for t in raw_themes]
        if isinstance(raw_themes, list) and raw_themes
        else list(DEFAULT_THEMES)
    )
    raw_rc = spec.get("responsive_checks")
    responsive_checks = (
        [str(c) for c in raw_rc]
        if isinstance(raw_rc, list)
        else list(RESPONSIVE_DEFECT_KINDS)
    )
    snapshot_keys = {str(u): make_snapshot_key(str(u)) for u in urls if u}
    payload = {
        "target_url": spec.get("target_url"),
        "urls": urls,
        "browser": str(spec.get("browser") or "chromium"),
        "viewports": viewports,
        "themes": themes,
        "responsive": bool(spec.get("responsive", False)),
        "responsive_checks": responsive_checks,
        "visual": bool(spec.get("visual", False)),
        "snapshot_keys": snapshot_keys,
        "accessibility": bool(spec.get("accessibility", False)),
        "timeout_seconds": int((spec.get("limits") or {}).get("timeout_seconds", 60) or 60),
        "allow_loopback_targets": bool(net_cfg.get("allow_loopback_targets", False)),
        "workspace_specs": combined_specs,
        **({"shard": str(spec["shard"])} if spec.get("shard") else {}),
        "storage_state_path": storage_state_container_path,
        "auth_headers_path": auth_headers_container_path,
    }
    (scratch_dir / "asta_blackbox_audit.mjs").write_text(
        _NODE_BLACKBOX_AUDIT_SCRIPT, encoding="utf-8"
    )
    (scratch_dir / "blackbox_input.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )
