import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { TestCasesPage } from '../pages/TestCasesPage';

describe('TestCasesPage', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('lists structured test cases and the manual checklist', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/projects')) {
        return new Response(
          JSON.stringify({ projects: [{ id: 'proj_1', name: 'polycalc' }] }),
          { status: 200 },
        );
      }
      if (url.includes('/cases')) {
        return new Response(
          JSON.stringify({
            project_id: 'proj_1',
            project_name: 'polycalc',
            mode: 'deterministic',
            notice: null,
            count: 2,
            approved_count: 1,
            manual_count: 1,
            selection: {
              types: ['api', 'exploratory'],
              level: null,
              techniques: ['boundary', 'checklist'],
              proposed: true,
              reasons: [],
            },
            cases: [
              {
                id: 'TC-001',
                use_case_id: 'UC-002',
                title: 'Perform Calculation: zero boundary',
                type: 'api',
                level: 'system',
                technique: 'boundary',
                box: 'grey',
                preconditions: [],
                steps: [{ action: 'POST /calc', input: 'a=0' }],
                expected_result: 'Handled without crash',
                expected_source: 'inferred',
                execution: 'automated',
                evidence: [],
                confidence: 'medium',
                status: 'approved',
                stale: false,
              },
              {
                id: 'TC-002',
                use_case_id: 'UC-002',
                title: 'Perform Calculation: exploratory checklist',
                type: 'exploratory',
                level: 'system',
                technique: 'checklist',
                box: 'black',
                preconditions: [],
                steps: [{ action: 'Explore freely', input: '' }],
                expected_result: 'Tester judgement',
                expected_source: 'evidence',
                execution: 'manual',
                evidence: [],
                confidence: 'medium',
                status: 'proposed',
                stale: false,
              },
            ],
          }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={['/cases']}>
        <TestCasesPage />
      </MemoryRouter>,
    );

    await waitFor(() =>
      expect(screen.getByText(/zero boundary/)).toBeInTheDocument(),
    );
    expect(screen.getByText('Manual checklist')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /generate cases/i })).toBeInTheDocument();
  });
});
