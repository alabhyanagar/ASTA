import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { RunSummary } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/StatusBadge';

export function RunsPage() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    apiRequest<{ runs: RunSummary[] }>('/api/v1/runs')
      .then((resp) => setRuns(resp.runs))
      .catch(setError)
      .finally(() => setLoading(false));
  }, []);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Runs</h1>
          <p className="page-subtitle">Monitor live runs, history, and reports.</p>
        </div>
      </div>

      <ErrorBanner error={error} />

      <div className="card">
        {loading ? (
          <p>Loading runs…</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Project</th>
                  <th>Plan</th>
                  <th>Status</th>
                  <th>Verdict</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.run_id}>
                    <td>
                      <Link to={`/runs/${encodeURIComponent(r.run_id)}`}>
                        <strong>{r.run_name || r.run_id}</strong>
                      </Link>
                      <div className="mono" style={{ fontSize: '0.78rem', color: 'var(--ink-muted)' }}>
                        {r.run_id}
                      </div>
                    </td>
                    <td>{r.project_name || r.project_id || '—'}</td>
                    <td>{r.plan_revision != null ? `rev ${r.plan_revision}` : '—'}</td>
                    <td>
                      <StatusBadge status={r.state || r.status} />
                    </td>
                    <td>{r.verdict || '—'}</td>
                    <td>
                      <div className="row-actions">
                        <Link className="btn btn-sm" to={`/runs/${encodeURIComponent(r.run_id)}`}>
                          Monitor
                        </Link>
                        <Link className="btn btn-sm" to={`/runs/${encodeURIComponent(r.run_id)}/report`}>
                          Report
                        </Link>
                      </div>
                    </td>
                  </tr>
                ))}
                {runs.length === 0 && (
                  <tr>
                    <td colSpan={6}>No runs recorded yet.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
