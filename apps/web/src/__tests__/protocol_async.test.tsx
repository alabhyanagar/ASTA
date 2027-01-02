import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { PlansPage } from '../pages/PlansPage';
import { RunDetailPage } from '../pages/RunDetailPage';

describe('RunDetailPage protocol & async panel', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('shows summary lines, assertions, schema diff and polling', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes('/protocol')) {
          return new Response(JSON.stringify({
            measured: true,
            summary_lines: ['Protocols: graphql 1/1'],
            protocols: { graphql: { passed: 1, total: 1, results: [{
              id: 'g1', name: 'hello', kind: 'graphql', status: 'passed',
              assertions: [{ name: 'data.hello', passed: true,
                             expected: 'world', actual: 'world' }],
              schema_diff: ['removed field Query.old'],
            }] } },
          }), { status: 200 });
        }
        if (url.includes('/async')) {
          return new Response(JSON.stringify({
            measured: true,
            summary_lines: ['Async: 1/1 outcomes verified (max wait 1.0s)'],
            async: { passed: 1, total: 1, max_wait_seconds: 1, results: [{
              id: 'a1', name: 'job', kind: 'async', status: 'passed',
              assertions: [],
              polling: { attempts: 3, elapsed_seconds: 1,
                         timeout_seconds: 10, poll_interval_ms: 500,
                         last_observed: 'done' },
            }] },
          }), { status: 200 });
        }
        if (url.includes('/mutation')) {
          return new Response(JSON.stringify({
            measured: false, mutation_score: null,
            mutation_score_label: 'not measured',
          }), { status: 200 });
        }
        if (url.includes('/mocks')) {
          return new Response(JSON.stringify({
            run_id: 'run_1', mocks: null, notice: 'none',
          }), { status: 200 });
        }
        if (url.includes('/cases')) {
          return new Response(JSON.stringify({
            project_id: 'proj_1', counts: {}, cases: [],
          }), { status: 200 });
        }
        return new Response(JSON.stringify({
          run_id: 'run_1', project_id: 'proj_1', state: 'completed',
          checks_total: 1, checks_completed: 1, checks_failed: 0,
          leases: [], checks: [],
        }), { status: 200 });
      }),
    );
    render(
      <MemoryRouter initialEntries={['/runs/run_1']}>
        <Routes>
          <Route path="/runs/:runId" element={<RunDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByText('Protocols: graphql 1/1')).toBeTruthy();
    expect(screen.getByText(/Async: 1\/1 outcomes verified/)).toBeTruthy();
    expect(screen.getByText(/removed field Query\.old/)).toBeTruthy();
    expect(screen.getByText(/Polling: 3 attempts/)).toBeTruthy();
  });
});

describe('PlansPage protocol/async spec options', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('sends techniques and spec files on create', async () => {
    const captured: { body: Record<string, unknown> | null } = { body: null };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.method === 'POST' && url.endsWith('/plans')) {
          captured.body = JSON.parse(String(init.body));
          return new Response(JSON.stringify({ plan_revision: 1 }),
                              { status: 201 });
        }
        if (url.endsWith('/plans/1')) {
          return new Response(JSON.stringify({
            plan_revision: 1, content_hash: 'abc', scope_types: ['api'],
            included_checks: [], excluded_checks: [],
            blocked_checks: [], unsupported_checks: [],
          }), { status: 200 });
        }
        return new Response(JSON.stringify({
          plans: captured.body ? [{ plan_revision: 1, scope_types: ['api'],
              content_hash: 'abc', status: 'draft' }] : [],
        }), { status: 200 });
      }),
    );
    render(
      <MemoryRouter initialEntries={['/projects/proj_1/plans']}>
        <Routes>
          <Route path="/projects/:projectId/plans" element={<PlansPage />} />
        </Routes>
      </MemoryRouter>,
    );
    fireEvent.change(
      await screen.findByLabelText(/Protocol spec files/),
      { target: { value: 'specs/protocol.json' } },
    );
    fireEvent.change(screen.getByLabelText(/Async spec files/), {
      target: { value: 'specs/async.json' },
    });
    fireEvent.click(screen.getByText('Create plan'));
    await waitFor(() => expect(captured.body).not.toBeNull());
    expect(captured.body?.techniques).toEqual(['protocol', 'async']);
    expect(captured.body?.protocol_checks).toEqual(['specs/protocol.json']);
    expect(captured.body?.async_checks).toEqual(['specs/async.json']);
  });
});
