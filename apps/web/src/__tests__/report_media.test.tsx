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
});
