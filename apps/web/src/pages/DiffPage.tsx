import { FormEvent, useEffect, useState } from 'react';

import { apiRequest } from '../api/client';
import type { DiffResult, RunSummary } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';

export function DiffPage() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [runA, setRunA] = useState('');
  const [runB, setRunB] = useState('');
  const [diff, setDiff] = useState<DiffResult | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    apiRequest<{ runs: RunSummary[] }>('/api/v1/runs')
      .then((resp) => {
        setRuns(resp.runs);
        if (resp.runs.length >= 2) {
          setRunA(resp.runs[1].run_id);
          setRunB(resp.runs[0].run_id);
        }
      })
      .catch(setError);
  }, []);

  const onCompare = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setDiff(null);
    try {
      const resp = await apiRequest<DiffResult>(
        `/api/v1/diff?run_a=${encodeURIComponent(runA)}&run_b=${encodeURIComponent(runB)}`,
      );
      setDiff(resp);
    } catch (err) {
      setError(err);
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Run Diff</h1>
          <p className="page-subtitle">Compare two saved runs to spot regressions and fixes.</p>
        </div>
      </div>

      <ErrorBanner error={error} />

      <div className="card">
        <form onSubmit={(e) => void onCompare(e)} className="row-actions" style={{ alignItems: 'flex-end' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label htmlFor="diff-run-a">Baseline run (A)</label>
            <select id="diff-run-a" value={runA} onChange={(e) => setRunA(e.target.value)} required>
              <option value="">Select run…</option>
              {runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.run_name || r.run_id} ({r.run_id})
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label htmlFor="diff-run-b">Target run (B)</label>
            <select id="diff-run-b" value={runB} onChange={(e) => setRunB(e.target.value)} required>
              <option value="">Select run…</option>
              {runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.run_name || r.run_id} ({r.run_id})
                </option>
              ))}
            </select>
          </div>
          <button type="submit" className="btn btn-primary" disabled={!runA || !runB}>
            Compare
          </button>
        </form>
      </div>

      {diff && (
        <>
          <div className="stats-grid">
            <div className="stat-tile">
              <div className="stat-label">Regressions</div>
              <div className="stat-value" style={{ color: 'var(--fail-ink)' }}>
                {diff.regressions.length}
              </div>
            </div>
            <div className="stat-tile">
              <div className="stat-label">Fixes</div>
              <div className="stat-value" style={{ color: 'var(--ok-ink)' }}>
                {diff.fixes.length}
              </div>
            </div>
            <div className="stat-tile">
              <div className="stat-label">New flaky</div>
              <div className="stat-value">{diff.new_flaky.length}</div>
            </div>
            <div className="stat-tile">
              <div className="stat-label">Duration delta</div>
              <div className="stat-value">{diff.total_duration_delta.toFixed(2)}s</div>
            </div>
            <div className="stat-tile">
              <div className="stat-label">Coverage delta</div>
              <div className="stat-value">
                {diff.coverage_delta?.delta != null
                  ? `${(diff.coverage_delta.delta * 100).toFixed(1)} pts`
                  : 'not measured'}
              </div>
            </div>
          </div>

          <div className="card">
            <h2>Regressions ({diff.regressions.length})</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Check</th>
                    <th>Type</th>
                    <th>Run A</th>
                    <th>Run B</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {diff.regressions.map((item, idx) => (
                    <tr key={idx}>
                      <td className="mono">{String(item.check_key || '')}</td>
                      <td>{String(item.test_type || '')}</td>
                      <td>{String(item.run_a_status || '')}</td>
                      <td>{String(item.run_b_status || '')}</td>
                      <td>{String(item.run_b_reason || '')}</td>
                    </tr>
                  ))}
                  {diff.regressions.length === 0 && (
                    <tr>
                      <td colSpan={5}>No regressions found.</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {diff.fixes.length > 0 && (
            <div className="card">
              <h2>Fixes ({diff.fixes.length})</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Check</th>
                      <th>Type</th>
                      <th>Run A</th>
                      <th>Run B</th>
                    </tr>
                  </thead>
                  <tbody>
                    {diff.fixes.map((item, idx) => (
                      <tr key={idx}>
                        <td className="mono">{String(item.check_key || '')}</td>
                        <td>{String(item.test_type || '')}</td>
                        <td>{String(item.run_a_status || '')}</td>
                        <td>{String(item.run_b_status || '')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
