import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { DefectItem } from '../api/types';
import { DefectsPage } from '../pages/DefectsPage';
import { RunDetailPage } from '../pages/RunDetailPage';

const defect = {
  id: 'DEF-002',
  case_id: 'TC-005',
  use_case_id: 'UC-002',
  title: 'Confirmed oracle',
  severity_suggestion: 'high',
  severity_confirmed: null,
  effective_severity: 'high',
  status: 'open',
  first_seen_run: 'run_g4_001',
  last_seen_run: 'run_g4_001',
  history: [
    { run_id: 'run_g4_001', verdict: 'failed', timestamp: '2026-12-31T10:00:03Z', note: '' },
  ],
  preconditions: ['calculator running'],
  steps: [{ action: 'Add 2 and 2', input: 'a=2, b=2' }],
  concrete_inputs: {},
  expected: 'result == 5',
  expected_source: 'spec',
  expected_confirmed: true,
  actual: 'assert 4 == 5',
  failure_detail: 'Traceback\nassert 4 == 5',
  message: 'assert 4 == 5',
  environment: {
    run_id: 'run_g4_001',
    plan_name: 'g4-plan',
    plan_revision: 1,
    plan_hash: 'abc',
    check_id: 'pytest_unit',
    adapter: 'pytest_unit',
    branch: null,
    commit: null,
    asta_version: '2.3.1',
  },
  evidence_refs: ['node:backend/tests/generated/test_tc_005.py::test_tc_005'],
  triage_cluster_id: null,
  markdown: '# DEF-002 — Confirmed oracle\n\n## Steps to reproduce\n',
};

const defectList = {
  project_id: 'proj_1',
  project_name: 'polycalc',
  count: 1,
  defects: [defect],
  index_markdown: '# Defects\n\n| DEF-002 |\n',
  notice: null,
};

describe('DefectsPage', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('lists defects, shows detail, confirms severity and closes', async () => {
    let current: DefectItem = { ...defect };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/projects')) {
        return new Response(
          JSON.stringify({ projects: [{ id: 'proj_1', name: 'polycalc' }] }),
          { status: 200 },
        );
      }
      if (url.includes('/defects/DEF-002/severity')) {
        const body = JSON.parse(String(init?.body ?? '{}'));
        expect(body).toEqual({ severity: 'low' });
        current = {
          ...current,
          severity_confirmed: 'low',
          effective_severity: 'low',
        };
        return new Response(JSON.stringify({ defect: current }), { status: 200 });
      }
      if (url.includes('/defects/DEF-002/close')) {
        current = { ...current, status: 'closed' };
        return new Response(JSON.stringify({ defect: current }), { status: 200 });
      }
      if (url.includes('/defects')) {
        return new Response(
          JSON.stringify({ ...defectList, defects: [current] }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);
    const createObjectURL = vi.fn(() => 'blob:defects');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal('URL', { ...URL, createObjectURL, revokeObjectURL });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    render(
      <MemoryRouter initialEntries={['/defects']}>
        <DefectsPage />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText('DEF-002')).toBeInTheDocument());
    expect(screen.getByText(/high \(suggested\)/)).toBeInTheDocument();
    expect(screen.getByText(/TC-005 \(UC-002\)/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^detail$/i }));
    await waitFor(() =>
      expect(screen.getByText(/Steps to reproduce/)).toBeInTheDocument(),
    );
    expect(screen.getByText(/Expected: result == 5/)).toBeInTheDocument();
    expect(screen.getByText(/Actual: assert 4 == 5/)).toBeInTheDocument();
    expect(screen.getByText(/Add 2 and 2/)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/confirm severity/i), {
      target: { value: 'low' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^confirm severity$/i }));
    await waitFor(() =>
      expect(screen.getAllByText(/low \(user-confirmed\)/).length).toBeGreaterThan(0),
    );

    fireEvent.click(screen.getByRole('button', { name: /export all/i }));
    expect(createObjectURL).toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: /^close defect$/i }));
    await waitFor(() =>
      expect(screen.getAllByText('closed').length).toBeGreaterThan(0),
    );
  });
});

const caseRow = {
  case_id: 'TC-001',
  use_case_id: 'UC-002',
  title: 'Perform Calculation: positive values',
  type: 'api',
  level: 'system',
  technique: 'use_case_scenario',
  box: 'black',
  execution: 'automated',
  preconditions: [],
  steps: [{ action: 'POST /calc', input: 'a=2, b=3' }],
  expected_result: 'result is 5',
  expected_source: 'inferred',
  expected_confirmed: false,
  evidence: [{ citation: 'backend/app.py:10', file: 'backend/app.py', line_start: 10, line_end: 12, symbol: 'calc', route: '/calc', url: null, note: null }],
  assertion_strength: 'weak',
  concrete_inputs: {},
  verdict: 'passed',
  reason: null,
  actual: 'assertions passed (node test_tc_001)',
  failure_detail: null,
  message: '',
  duration_seconds: 0.25,
  attempt: 1,
  attempt_number: 1,
  node_id: 'test_tc_001',
  check_id: 'pytest_unit',
  declined: false,
  weak_assertions: true,
  weak_reason: 'weak assertions — expected result inferred, not user-confirmed',
  detail_source: 'plan_snapshot',
  defect_id: null,
  selection_reasons: [],
};

describe('RunDetailPage per-case table', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders verdicts, weak flag, pending reason, defect link and detail', async () => {
    const failed = {
      ...caseRow,
      case_id: 'TC-005',
      title: 'Confirmed oracle',
      verdict: 'failed',
      expected_result: 'result == 5',
      expected_source: 'spec',
      expected_confirmed: true,
      actual: 'assert 4 == 5',
      weak_assertions: false,
      weak_reason: null,
      defect_id: 'DEF-002',
    };
    const pending = {
      ...caseRow,
      case_id: 'TC-003',
      title: 'Declined case',
      verdict: 'pending',
      actual: null,
      reason: 'no concretizable inputs (declined)',
      weak_assertions: false,
      weak_reason: null,
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/cases')) {
        return new Response(
          JSON.stringify({
            project_id: 'proj_1',
            project_name: 'polycalc',
            run_id: 'run_001',
            run_name: null,
            verdict: 'Failures found',
            counts: { passed: 1, failed: 1, pending: 1, total: 3 },
            detail_source: 'plan_snapshot',
            detail_note: null,
            groups: [],
            cases: [caseRow, failed, pending],
            rejected_case_ids: [],
            notice: null,
          }),
          { status: 200 },
        );
      }
      return new Response(
        JSON.stringify({
          run_id: 'run_001',
          project_id: 'proj_1',
          state: 'completed',
          checks_total: 1,
          checks_completed: 1,
          checks_failed: 1,
          leases: [],
          checks: [],
        }),
        { status: 200 },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={['/runs/run_001']}>
        <Routes>
          <Route path="/runs/:runId" element={<RunDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() =>
      expect(screen.getByText(/Test Cases \(3\)/)).toBeInTheDocument(),
    );
    expect(screen.getByText(/passed: 1/)).toBeInTheDocument();
    expect(screen.getByText(/weak — expected inferred/)).toBeInTheDocument();
    expect(screen.getByText('passed')).toBeInTheDocument();
    expect(screen.getByText('failed')).toBeInTheDocument();
    expect(screen.getByText('pending')).toBeInTheDocument();
    expect(screen.getByText(/no concretizable inputs/)).toBeInTheDocument();
    const defectLink = screen.getByRole('link', { name: 'DEF-002' });
    expect(defectLink.getAttribute('href')).toContain('/defects?project=proj_1');

    const detailButtons = screen.getAllByRole('button', { name: /^detail$/i });
    fireEvent.click(detailButtons[1]);
    await waitFor(() =>
      expect(screen.getByText(/Expected: result == 5/)).toBeInTheDocument(),
    );
    expect(screen.getByText(/Actual: assert 4 == 5/)).toBeInTheDocument();
  });
});
