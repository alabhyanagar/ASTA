import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { GeneratedTestsPage } from '../pages/GeneratedTestsPage';

const bundle = {
  project_id: 'proj_1',
  project_name: 'polycalc',
  mode: 'deterministic',
  notice: null,
  notices: ['1 generated test(s) have weak (inferred) assertions: TC-001.'],
  count: 1,
  approved_count: 1,
  concrete_count: 0,
  weak_count: 1,
  user_confirmed_count: 0,
  content_hash: 'abc123hash',
  approved_hash: 'abc123hash',
  applied_branch: null,
  applied_commit: null,
  applied_base_branch: null,
  pr_url: null,
  declined: [{ case_id: 'TC-004', reason: 'ui codegen not supported' }],
  files: [
    {
      path: 'backend/tests/generated/test_asta_api_calc.py',
      hash: 'filehash',
      case_ids: ['TC-001'],
    },
  ],
  tests: [
    {
      case_id: 'TC-001',
      use_case_id: 'UC-002',
      title: 'Perform Calculation: positive values',
      type: 'api',
      target_file: 'backend/tests/generated/test_asta_api_calc.py',
      test_name: 'test_tc_001_positive_values',
      node_id:
        'backend/tests/generated/test_asta_api_calc.py::test_tc_001_positive_values',
      generator: 'template',
      assertion_strength: 'weak',
      expected_source: 'inferred',
      concrete_inputs: { method: 'POST', path: '/calc', body: { a: 2, b: 3 } },
      assertions: [{ kind: 'status_not_5xx', field: null, value: null }],
      status: 'approved',
      code: 'def test_tc_001_positive_values():\n    assert True\n',
    },
  ],
  diff: '--- /dev/null\n+++ b/backend/tests/generated/test_asta_api_calc.py\n+def test_tc_001_positive_values():\n',
  diff_label: 'approved',
};

describe('GeneratedTestsPage', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('labels weak assertions, shows diff, and gates apply on explicit confirm', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/projects')) {
        return new Response(
          JSON.stringify({ projects: [{ id: 'proj_1', name: 'polycalc' }] }),
          { status: 200 },
        );
      }
      if (url.includes('/codegen/apply')) {
        const body = JSON.parse(String(init?.body ?? '{}'));
        expect(body).toEqual({ confirm: true, content_hash: 'abc123hash' });
        return new Response(
          JSON.stringify({
            ...bundle,
            applied_branch: 'asta/generated-tests-20261231-abc123ha',
            applied_commit: 'deadbeef',
            apply: {
              branch: 'asta/generated-tests-20261231-abc123ha',
              commit: 'deadbeef',
              already_applied: false,
              pr_url: null,
              message: 'Applied on branch asta/generated-tests-20261231-abc123ha.',
            },
          }),
          { status: 200 },
        );
      }
      if (url.includes('/codegen')) {
        return new Response(JSON.stringify(bundle), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={['/codegen']}>
        <GeneratedTestsPage />
      </MemoryRouter>,
    );

    await waitFor(() =>
      expect(screen.getByText(/positive values/)).toBeInTheDocument(),
    );
    expect(screen.getAllByText(/weak \(inferred\)/).length).toBeGreaterThan(0);
    expect(screen.getByText('template')).toBeInTheDocument();
    expect(screen.getByText(/Declined cases/)).toBeInTheDocument();
    expect(screen.getByText(/ui codegen not supported/)).toBeInTheDocument();
    expect(
      screen.getByText(/\+\+\+ b\/backend\/tests\/generated/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /generate code \(deterministic\)/i }),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^approve$/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^reject$/i })).toBeInTheDocument();

    const applyBtn = screen.getByRole('button', { name: /apply approved tests/i });
    expect(applyBtn).toBeDisabled();
    fireEvent.click(screen.getByLabelText(/i reviewed this diff and confirm/i));
    expect(applyBtn).not.toBeDisabled();
    fireEvent.click(applyBtn);
    await waitFor(() =>
      expect(screen.getAllByText(/Applied on branch/).length).toBeGreaterThan(0),
    );
  });
});
