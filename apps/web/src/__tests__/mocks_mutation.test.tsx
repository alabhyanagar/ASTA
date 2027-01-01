import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { MocksPage } from '../pages/MocksPage';
import { RunDetailPage } from '../pages/RunDetailPage';

const stub = {
  id: 'MOCK-001',
  name: 'get-health',
  service: 'default',
  method: 'GET',
  path_pattern: '/health',
  response_status: 200,
  response_body: { ok: true },
  delay_ms: 0,
  fault_mode: 'none',
  status: 'proposed',
  inferred: true,
  source: 'g1_route',
  evidence: 'backend/app.py',
  redactions: [],
};

describe('MocksPage', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('lists inferred stubs and approves all', async () => {
    let approved = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/v1/projects')) {
          return new Response(
            JSON.stringify({ projects: [{ id: 'proj_1', name: 'polycalc' }] }),
            { status: 200 },
          );
        }
        if (url.includes('/mocks/approve-all')) approved = true;
        return new Response(
          JSON.stringify({
            count: 1,
            approved_count: approved ? 1 : 0,
            services: ['default'],
            stubs: [{ ...stub, status: approved ? 'approved' : 'proposed' }],
          }),
          { status: 200 },
        );
      }),
    );
    render(
      <MemoryRouter>
        <MocksPage />
      </MemoryRouter>,
    );
    expect(await screen.findByText('MOCK-001')).toBeTruthy();
    expect(screen.getByText(/inferred body/)).toBeTruthy();
    fireEvent.click(screen.getByText('Approve all'));
    await waitFor(() =>
      expect(screen.getByText(/1 stub\(s\), 1 approved/)).toBeTruthy(),
    );
  });
});

describe('RunDetailPage mutation panel', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('shows mutation score, survivors and unstubbed journal', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/mutation')) {
          return new Response(
            JSON.stringify({
              measured: true,
              mutation_score: 0.5,
              mutation_score_label: '50.0%',
              counts: { killed: 1, survived: 1, timeout: 0, no_coverage: 0 },
              per_file: [
                { file: 'backend/app.py', killed: 1, survived: 1, mutation_score: 0.5 },
              ],
              survivors: [
                {
                  id: 'm2',
                  file: 'backend/app.py',
                  line: 6,
                  operator: 'arithmetic',
                  original: 'a + b',
                  mutated: 'a - b',
                  status: 'survived',
                  suggested_case_id: 'TC-009',
                },
              ],
            }),
            { status: 200 },
          );
        }
        if (url.includes('/mocks')) {
          return new Response(
            JSON.stringify({
              run_id: 'run_1',
              mocks: {
                runtime_label: 'built-in ASTA stub server (sandbox-only)',
                verified: false,
                journal: [
                  {
                    service: 'default',
                    method: 'GET',
                    path: '/trap',
                    status: 404,
                    matched: false,
                    unstubbed: true,
                  },
                ],
                unstubbed: [{ path: '/trap' }],
                findings: ['Unstubbed mock call: GET /trap'],
              },
            }),
            { status: 200 },
          );
        }
        if (url.includes('/cases')) {
          return new Response(
            JSON.stringify({ project_id: 'proj_1', counts: {}, cases: [] }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            run_id: 'run_1',
            project_id: 'proj_1',
            state: 'completed',
            checks_total: 1,
            checks_completed: 1,
            checks_failed: 0,
            leases: [],
            checks: [],
          }),
          { status: 200 },
        );
      }),
    );
    render(
      <MemoryRouter initialEntries={['/runs/run_1']}>
        <Routes>
          <Route path="/runs/:runId" element={<RunDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByText(/Mutation score:/)).toBeTruthy();
    expect(screen.getAllByText(/50\.0%/).length).toBeGreaterThan(0);
    expect(screen.getByText(/suggested case TC-009/)).toBeTruthy();
    expect(screen.getByText(/Unstubbed mock call/)).toBeTruthy();
  });
});
