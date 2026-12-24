import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ReportPage } from '../pages/ReportPage';

describe('ReportPage bug cards and trace viewer', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('distinguishes deterministic bug cards from advisory AI explanations and renders trace timeline', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/bug-cards')) {
          return new Response(
            JSON.stringify({
              run_id: 'run_001',
              verdict: 'Failures found',
              bug_cards: [
                {
                  bug_id: 'bug_1',
                  title: 'Login button broken',
                  severity: 'high',
                  category: 'ui_failure',
                  affected_checks: ['chk_1'],
                  evidence_refs: [{ artifact_id: 'art_1111111111111111' }],
                  ai_explanation: { summary: 'Possible selector regression.' },
                },
              ],
            }),
            { status: 200 },
          );
        }
        if (url.endsWith('/artifacts')) {
          return new Response(
            JSON.stringify({
              artifacts: [
                {
                  artifact_id: 'art_1111111111111111',
                  artifact_type: 'trace',
                  content_hash: 'deadbeef',
                  redaction_state: 'checked_clean',
                  size_bytes: 1200,
                  created_at: '2026-12-23T00:00:00Z',
                  run_id: 'run_001',
                  project_id: 'proj_1',
                },
              ],
            }),
            { status: 200 },
          );
        }
        if (url.endsWith('/reports')) {
          return new Response(JSON.stringify({ formats: [] }), { status: 200 });
        }
        if (url.endsWith('/trace')) {
          return new Response(
            JSON.stringify({
              schema_version: '1.0',
              artifact_id: 'art_1111111111111111',
              event_count: 1,
              truncated: false,
              total_duration_ms: 42.5,
              events: [
                {
                  call_id: 'c1',
                  action: 'page.goto',
                  url: 'https://example.test/',
                  duration_ms: 42.5,
                  error: null,
                },
              ],
              console_errors: [],
              network_errors: [],
              warnings: [],
            }),
            { status: 200 },
          );
        }
        return new Response('{}', { status: 200 });
      }),
    );

    render(
      <MemoryRouter initialEntries={['/runs/run_001/report']}>
        <Routes>
          <Route path="/runs/:runId/report" element={<ReportPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText(/Login button broken/)).toBeInTheDocument());
    expect(screen.getByText(/AI-inferred \(advisory\)/)).toBeInTheDocument();
    expect(screen.getByText(/Deterministic:/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: /Artifacts & Trace/i }));
    await waitFor(() => expect(screen.getByText('page.goto')).toBeInTheDocument());
    expect(screen.getByText('https://example.test/')).toBeInTheDocument();
  });

  it('auto-selects visual_diff for Blob preview and renders browser/viewport/theme provenance pills', async () => {
    const createObjectURL = vi.fn(() => 'blob:visual-diff-preview');
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: revokeObjectURL, configurable: true });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/bug-cards')) {
        return new Response(
          JSON.stringify({
            run_id: 'run_vis',
            verdict: 'Failures found',
            bug_cards: [],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/artifacts')) {
        return new Response(
          JSON.stringify({
            artifacts: [
              {
                artifact_id: 'art_1111111111111111',
                artifact_type: 'trace',
                content_hash: 'aaa',
                redaction_state: 'checked_clean',
                size_bytes: 1200,
                created_at: '2026-12-24T00:00:00Z',
                run_id: 'run_vis',
                project_id: 'proj_1',
              },
              {
                artifact_id: 'art_2222222222222222',
                artifact_type: 'visual_diff',
                content_hash: 'bbb',
                redaction_state: 'checked_clean',
                size_bytes: 2048,
                created_at: '2026-12-24T00:00:00Z',
                run_id: 'run_vis',
                project_id: 'proj_1',
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/reports')) {
        return new Response(
          JSON.stringify({
            formats: [{ format: 'json', filename: 'report.json', exists: true, size_bytes: 512 }],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/reports/json')) {
        return new Response(
          JSON.stringify({
            run_id: 'run_vis',
            verdict: 'Failures found',
            checks: [
              {
                check_id: 'chk_vis',
                check_key: 'Check(capability=playwright_ui, browser=firefox)',
                capability_id: 'playwright_ui',
                test_type: 'ui',
                browser: 'firefox',
                viewport: 'mobile',
                theme: 'dark',
                status: 'Failed',
              },
            ],
            visual_diffs: [
              {
                snapshot_key: 'checkout_1234abcd',
                browser: 'firefox',
                viewport: 'mobile',
                theme: 'dark',
                status: 'failed',
                diff_ratio: 0.025,
                dimension_mismatch: true,
                dom_changes: ['shifted button#0'],
                diff_artifact_id: 'art_2222222222222222',
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/v1/artifacts/art_2222222222222222')) {
        return new Response(new Blob(['png-bytes'], { type: 'image/png' }), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={['/runs/run_vis/report']}>
        <Routes>
          <Route path="/runs/:runId/report" element={<ReportPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText('checkout_1234abcd')).toBeInTheDocument());
    expect(screen.getAllByText('firefox').length).toBeGreaterThan(0);
    expect(screen.getAllByText('mobile').length).toBeGreaterThan(0);
    expect(screen.getAllByText('dark').length).toBeGreaterThan(0);
    expect(screen.getByText('2.50%')).toBeInTheDocument();
    expect(screen.getByText(/shifted button#0/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: /Artifacts & Trace/i }));
    await waitFor(() => {
      const img = screen.getByRole('img', { name: /visual diff art_2222222222222222/i });
      expect(img).toHaveAttribute('src', 'blob:visual-diff-preview');
    });
    expect(createObjectURL).toHaveBeenCalledTimes(1);
  });

  it('falls back to /findings when /reports/json fails and downloads layout_audit as .json', async () => {
    const createObjectURL = vi.fn(() => 'blob:layout-audit');
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: revokeObjectURL, configurable: true });

    const clickedDownloads: string[] = [];
    const origCreateElement = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tagName: string) => {
      const el = origCreateElement(tagName);
      if (tagName.toLowerCase() === 'a') {
        vi.spyOn(el as HTMLAnchorElement, 'click').mockImplementation(() => {
          clickedDownloads.push((el as HTMLAnchorElement).download);
        });
      }
      return el;
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/bug-cards')) {
          return new Response(JSON.stringify({ run_id: 'run_fb', verdict: 'Failed', bug_cards: [] }), {
            status: 200,
          });
        }
        if (url.endsWith('/artifacts')) {
          return new Response(
            JSON.stringify({
              artifacts: [
                {
                  artifact_id: 'art_audit_001',
                  artifact_type: 'layout_audit',
                  content_hash: 'ccc',
                  redaction_state: 'checked_clean',
                  size_bytes: 128,
                  created_at: '2026-12-24T00:00:00Z',
                  run_id: 'run_fb',
                  project_id: 'proj_1',
                },
              ],
            }),
            { status: 200 },
          );
        }
        if (url.endsWith('/reports')) {
          return new Response(
            JSON.stringify({
              formats: [{ format: 'json', filename: 'report.json', exists: true, size_bytes: 512 }],
            }),
            { status: 200 },
          );
        }
        if (url.endsWith('/reports/json')) {
          return new Response('boom', { status: 500 });
        }
        if (url.endsWith('/findings')) {
          return new Response(
            JSON.stringify({
              checks: [
                {
                  check_id: 'chk_fb',
                  check_key: 'Check(capability=playwright_ui, browser=webkit)',
                  capability_id: 'playwright_ui',
                  test_type: 'ui',
                  browser: 'webkit',
                  status: 'Failed',
                },
              ],
              visual_diffs: [
                {
                  snapshot_key: 'fallback_snap',
                  browser: 'webkit',
                  viewport: 'desktop',
                  theme: 'light',
                  status: 'failed',
                  diff_ratio: 0.05,
                },
              ],
            }),
            { status: 200 },
          );
        }
        if (url.endsWith('/api/v1/artifacts/art_audit_001')) {
          return new Response(new Blob(['{"entries":[]}'], { type: 'application/json' }), {
            status: 200,
          });
        }
        return new Response('{}', { status: 200 });
      }),
    );

    render(
      <MemoryRouter initialEntries={['/runs/run_fb/report']}>
        <Routes>
          <Route path="/runs/:runId/report" element={<ReportPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText('fallback_snap')).toBeInTheDocument());
    expect(screen.getAllByText('webkit').length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('tab', { name: /Artifacts & Trace/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    fireEvent.click(screen.getByRole('button', { name: 'Download' }));

    await waitFor(() => expect(clickedDownloads).toEqual(['art_audit_001.json']));
  });
});
