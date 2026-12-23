import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import { streamSse } from '../api/sse';
import type { LeaseRow, RunCheckRow, RunDetail } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/StatusBadge';

const TERMINAL_STATES = new Set(['completed', 'failed', 'partial', 'blocked', 'cancelled', 'no_result']);

export function RunDetailPage() {
  const { runId = '' } = useParams();
  const navigate = useNavigate();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [announcement, setAnnouncement] = useState('');
  const [error, setError] = useState<unknown>(null);

  const loadSnapshot = async () => {
    try {
      const data = await apiRequest<RunDetail>(`/api/v1/runs/${encodeURIComponent(runId)}`);
      setRun(data);
      return data;
    } catch (err) {
      setError(err);
      return null;
    }
  };

  useEffect(() => {
    setRun(null);
    setError(null);
    setAnnouncement('');
    const controller = new AbortController();
    let pollTimer: number | undefined;

    void loadSnapshot().then((initial) => {
      if (controller.signal.aborted) return;
      if (initial?.state && TERMINAL_STATES.has(initial.state)) return;

      void streamSse(`/api/v1/runs/${encodeURIComponent(runId)}/events`, {
        signal: controller.signal,
        onMessage: (msg) => {
          try {
            const payload = JSON.parse(msg.data) as Record<string, unknown>;
            if (msg.event === 'run_state' || msg.event === 'run_finished') {
              const nextState = String(payload.state || '');
              setAnnouncement(`Run ${runId} state updated to ${nextState}`);
              setRun((prev) => ({
                run_id: runId,
                project_id: String(payload.project_id || prev?.project_id || ''),
                state: nextState,
                checks_total: Number(payload.checks_total ?? prev?.checks_total ?? 0),
                checks_completed: Number(payload.checks_completed ?? prev?.checks_completed ?? 0),
                checks_failed: Number(payload.checks_failed ?? prev?.checks_failed ?? 0),
                checks_blocked: Number(payload.checks_blocked ?? prev?.checks_blocked ?? 0),
                checks_unsupported: Number(payload.checks_unsupported ?? prev?.checks_unsupported ?? 0),
                leases: prev?.leases || [],
                checks: prev?.checks || [],
                startup_error: typeof payload.error === 'string' ? payload.error : prev?.startup_error,
              }));
              if (msg.event === 'run_finished') {
                void loadSnapshot();
              }
            } else if (msg.event === 'check_updated') {
              const updated = payload as unknown as RunCheckRow;
              setRun((prev) => {
                if (!prev) return prev;
                const others = prev.checks.filter((c) => c.check_id !== updated.check_id);
                return { ...prev, checks: [...others, updated].sort((a, b) => a.check_key.localeCompare(b.check_key)) };
              });
            } else if (msg.event === 'lease_updated') {
              const leases = Array.isArray(payload.leases) ? (payload.leases as LeaseRow[]) : [];
              setRun((prev) => (prev ? { ...prev, leases } : prev));
            }
          } catch {
            // Ignore malformed SSE event payloads.
          }
        },
        onError: () => {
          // Graceful polling fallback if SSE stream drops.
          pollTimer = window.setInterval(() => {
            void loadSnapshot().then((snap) => {
              if (snap?.state && TERMINAL_STATES.has(snap.state) && pollTimer) {
                window.clearInterval(pollTimer);
              }
            });
          }, 2000);
        },
      });
    });

    return () => {
      controller.abort();
      if (pollTimer) window.clearInterval(pollTimer);
    };
  }, [runId]);

  const onCancel = async () => {
    setError(null);
    try {
      await apiRequest(`/api/v1/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST' });
      await loadSnapshot();
    } catch (err) {
      setError(err);
    }
  };

  const onRerun = async (flakeCheck: boolean) => {
    setError(null);
    try {
      const resp = await apiRequest<{ run_id: string }>(`/api/v1/runs/${encodeURIComponent(runId)}/rerun`, {
        method: 'POST',
        body: JSON.stringify({ flake_check: flakeCheck }),
      });
      navigate(`/runs/${encodeURIComponent(resp.run_id)}`);
    } catch (err) {
      setError(err);
    }
  };

  const isActive = run?.state ? !TERMINAL_STATES.has(run.state) : false;

  return (
    <div>
      <div className="sr-only" aria-live="polite">
        {announcement}
      </div>

      <div className="page-header">
        <div>
          <h1>Run {runId}</h1>
          <p className="page-subtitle mono">
            Project: {run?.project_id || '—'}
          </p>
        </div>
        <div className="row-actions">
          {isActive && (
            <button type="button" className="btn btn-danger" onClick={() => void onCancel()}>
              Cancel run
            </button>
          )}
          <button type="button" className="btn" onClick={() => void onRerun(false)}>
            Rerun
          </button>
          <button type="button" className="btn" onClick={() => void onRerun(true)}>
            Flake check
          </button>
          <Link className="btn btn-primary" to={`/runs/${encodeURIComponent(runId)}/report`}>
            Open report
          </Link>
        </div>
      </div>

      <ErrorBanner error={error} />
      {run?.startup_error && <div className="error-banner" role="alert">{run.startup_error}</div>}

      <div className="stats-grid">
        <div className="stat-tile">
          <div className="stat-label">State</div>
          <div style={{ marginTop: 8 }}>
            <StatusBadge status={run?.state || 'initializing'} />
          </div>
        </div>
        <div className="stat-tile">
          <div className="stat-label">Checks total</div>
          <div className="stat-value">{run?.checks_total ?? 0}</div>
        </div>
        <div className="stat-tile">
          <div className="stat-label">Completed</div>
          <div className="stat-value">{run?.checks_completed ?? 0}</div>
        </div>
        <div className="stat-tile">
          <div className="stat-label">Failed</div>
          <div className="stat-value">{run?.checks_failed ?? 0}</div>
        </div>
      </div>

      <div className="card">
        <h2>Active Worker Leases ({run?.leases.length ?? 0})</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Worker</th>
                <th>Check</th>
                <th>Resource Group</th>
                <th>Acquired</th>
              </tr>
            </thead>
            <tbody>
              {(run?.leases || []).map((l) => (
                <tr key={l.lease_id}>
                  <td className="mono">{l.worker_id}</td>
                  <td className="mono">{l.check_id}</td>
                  <td>{l.resource_group || 'default'}</td>
                  <td className="mono">{l.acquired_at || '—'}</td>
                </tr>
              ))}
              {(run?.leases || []).length === 0 && (
                <tr>
                  <td colSpan={4}>No active leases.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="card">
        <h2>Checks ({run?.checks.length ?? 0})</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Check</th>
                <th>Capability</th>
                <th>State</th>
                <th>Attempts</th>
                <th>Worker</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              {(run?.checks || []).map((c) => (
                <tr key={c.check_id}>
                  <td className="mono">{c.check_key}</td>
                  <td className="mono">{c.capability_id}</td>
                  <td>
                    <StatusBadge status={c.state} />
                  </td>
                  <td>{c.attempt_count}</td>
                  <td className="mono">{c.worker_id || '—'}</td>
                  <td>{c.error_message || ''}</td>
                </tr>
              ))}
              {(run?.checks || []).length === 0 && (
                <tr>
                  <td colSpan={6}>Waiting for check execution updates…</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
