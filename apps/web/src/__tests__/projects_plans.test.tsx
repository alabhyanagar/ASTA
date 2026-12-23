import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { PlansPage } from '../pages/PlansPage';

describe('PlansPage approval hash guard', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('requires explicit hash review checkbox before posting approval', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/plans') && (!init || init.method === undefined)) {
        return new Response(
          JSON.stringify({
            plans: [
              {
                plan_revision: 1,
                plan_name: 'p1',
                content_hash: 'abc123def456',
                scope_types: ['unit'],
                approved: false,
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/plans/1')) {
        return new Response(
          JSON.stringify({
            plan_revision: 1,
            plan_name: 'p1',
            content_hash: 'abc123def456',
            scope_types: ['unit'],
            included_checks: [
              {
                key: 'Check(test_level=unit)',
                capability_id: 'pytest_unit',
                risk_level: 'low',
                expectation_source: 'existing_test',
                command: ['pytest'],
              },
            ],
            excluded_checks: [],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/approvals') && init?.method === 'POST') {
        return new Response(JSON.stringify({ status: 'approved' }), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <MemoryRouter initialEntries={['/projects/proj_1/plans']}>
        <Routes>
          <Route path="/projects/:projectId/plans" element={<PlansPage />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText(/Plan Revision 1/)).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /approve plan/i }));

    const confirmBtn = screen.getByRole('button', { name: /confirm approval/i });
    expect(confirmBtn).toBeDisabled();

    fireEvent.click(screen.getByLabelText(/reviewed the included checks/i));
    expect(confirmBtn).toBeEnabled();
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      const approvalCall = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/approvals'));
      expect(approvalCall).toBeTruthy();
      expect(JSON.parse(String(approvalCall?.[1]?.body))).toMatchObject({
        content_hash: 'abc123def456',
        confirm_all: true,
      });
    });
  });
});
