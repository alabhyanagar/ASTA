import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { UseCasesPage } from '../pages/UseCasesPage';

describe('UseCasesPage', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('lists evidence-cited use cases for the selected project', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/projects')) {
        return new Response(
          JSON.stringify({
            projects: [{ id: 'proj_1', name: 'polycalc' }],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/usecases')) {
        return new Response(
          JSON.stringify({
            project_id: 'proj_1',
            project_name: 'polycalc',
            mode: 'deterministic',
            notice: null,
            count: 1,
            approved_count: 0,
            use_cases: [
              {
                id: 'UC-001',
                title: 'Calculate expression',
                actor: 'User',
                goal: 'POST /calc',
                flows: ['Call POST /calc'],
                alternate_flows: [],
                preconditions: [],
                evidence: [
                  {
                    file: 'backend/app.py',
                    line_start: 10,
                    line_end: 20,
                    symbol: 'calculate',
                    route: 'POST /calc',
                    url: null,
                    citation: 'backend/app.py:10-20',
                  },
                ],
                confidence: 'high',
                source: 'code',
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
      <MemoryRouter initialEntries={['/usecases']}>
        <UseCasesPage />
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText('Calculate expression')).toBeInTheDocument());
    expect(screen.getByText('UC-001')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /run understand/i })).toBeInTheDocument();
  });
});
