import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { RunDetailPage } from '../pages/RunDetailPage';

describe('RunDetailPage live SSE', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('streams run_state and lease_updated events without putting JWT in URL', async () => {
    window.sessionStorage.setItem('asta_access_token', 'jwt-header-only');
    const encoder = new TextEncoder();
    const sseStream = new ReadableStream({
      start(controller) {
        controller.enqueue(
          encoder.encode(
            'event: run_state\ndata: {"run_id":"run_001","project_id":"proj_1","state":"running","checks_total":1,"checks_completed":0,"checks_failed":0}\n\n',
          ),
        );
        controller.enqueue(
          encoder.encode(
            'event: lease_updated\ndata: {"run_id":"run_001","leases":[{"lease_id":"l1","run_id":"run_001","check_id":"chk_1","worker_id":"w_1","resource_group":"sidecar"}]}\n\n',
          ),
        );
        controller.close();
      },
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/events')) {
        return new Response(sseStream, {
          status: 200,
          headers: { 'Content-Type': 'text/event-stream' },
        });
      }
      return new Response(
        JSON.stringify({
          run_id: 'run_001',
          project_id: 'proj_1',
          state: 'initializing',
          checks_total: 1,
          checks_completed: 0,
          checks_failed: 0,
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

    await waitFor(() => expect(screen.getByText('w_1')).toBeInTheDocument());
    expect(screen.getByText('sidecar')).toBeInTheDocument();

    const sseCall = fetchMock.mock.calls.find(([u]) => String(u).endsWith('/events'));
    expect(sseCall).toBeTruthy();
    expect(String(sseCall?.[0])).not.toContain('jwt-header-only');
    expect((sseCall?.[1]?.headers as Record<string, string>).Authorization).toBe(
      'Bearer jwt-header-only',
    );
  });
});
