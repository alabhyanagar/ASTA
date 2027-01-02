import { Fragment, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import { streamSse } from '../api/sse';
import type { AsyncResults, LeaseRow, MutationResults, ProtocolAsyncResult, ProtocolResults, M5dResults, MobileResults, RunCaseReport, RunCaseRow, RunCheckRow, RunDetail, RunMocks } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/StatusBadge';

const TERMINAL_STATES = new Set(['completed', 'failed', 'partial', 'blocked', 'cancelled', 'no_result']);

export function RunDetailPage() {
  const { runId = '' } = useParams();
  const navigate = useNavigate();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [caseReport, setCaseReport] = useState<RunCaseReport | null>(null);
  const [mutation, setMutation] = useState<MutationResults | null>(null);
  const [runMocks, setRunMocks] = useState<RunMocks | null>(null);
  const [protocol, setProtocol] = useState<ProtocolResults | null>(null);
  const [asyncResults, setAsyncResults] = useState<AsyncResults | null>(null);
  const [m5d, setM5d] = useState<M5dResults | null>(null);
  const [mobile, setMobile] = useState<MobileResults | null>(null);
  const [expandedCase, setExpandedCase] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState('');
  const [error, setError] = useState<unknown>(null);

  const loadCases = async (projectId: string) => {
    if (!projectId) return;
    try {
      const data = await apiRequest<RunCaseReport>(
        `/api/v1/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/cases`,
      );
      // Tolerate unexpected payloads: an absent case list is "no cases",
      // never a crash of the run view.
      setCaseReport(Array.isArray(data?.cases) ? data : null);
    } catch {
      setCaseReport(null);
    }
  };

  const loadSnapshot = async () => {
    try {
      const data = await apiRequest<RunDetail>(`/api/v1/runs/${encodeURIComponent(runId)}`);
      setRun(data);
      // Per-case results exist once the run finishes; don't refetch
      // (and re-sync defects server-side) on every live poll.
      if (!data.state || TERMINAL_STATES.has(data.state)) {
        void loadCases(data.project_id);
        void apiRequest<MutationResults>(
          `/api/v1/runs/${encodeURIComponent(runId)}/mutation`,
        ).then(setMutation).catch(() => setMutation(null));
        void apiRequest<RunMocks>(
          `/api/v1/runs/${encodeURIComponent(runId)}/mocks`,
        ).then(setRunMocks).catch(() => setRunMocks(null));
        void apiRequest<ProtocolResults>(
          `/api/v1/runs/${encodeURIComponent(runId)}/protocol`,
        ).then(setProtocol).catch(() => setProtocol(null));
        void apiRequest<AsyncResults>(
          `/api/v1/runs/${encodeURIComponent(runId)}/async`,
        ).then(setAsyncResults).catch(() => setAsyncResults(null));
        void apiRequest<M5dResults>(
          `/api/v1/runs/${encodeURIComponent(runId)}/m5d`,
        ).then(setM5d).catch(() => setM5d(null));
        void apiRequest<MobileResults>(
          `/api/v1/runs/${encodeURIComponent(runId)}/mobile`,
        ).then(setMobile).catch(() => setMobile(null));
      }
      return data;
    } catch (err) {
      setError(err);
      return null;
    }
  };

  useEffect(() => {
    setRun(null);
    setCaseReport(null);
    setExpandedCase(null);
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

      <div className="card">
        <h2>Test Cases ({caseReport?.cases.length ?? 0})</h2>
        {caseReport?.detail_note ? <p>{caseReport.detail_note}</p> : null}
        {caseReport && caseReport.cases.length > 0 ? (
          <p>
            {Object.entries(caseReport.counts)
              .filter(([k, v]) => k !== 'total' && v > 0)
              .map(([k, v]) => `${k}: ${v}`)
              .join(' · ')}
          </p>
        ) : (
          <p>
            {caseReport?.notice ||
              'No per-test-case results for this run yet. Case results are recorded for runs of a plan created with --from-cases.'}
          </p>
        )}
        {caseReport && caseReport.cases.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Case</th>
                  <th>Title</th>
                  <th>Use Case</th>
                  <th>Type / Level / Technique</th>
                  <th>Verdict</th>
                  <th>Expected</th>
                  <th>Actual</th>
                  <th>Duration</th>
                  <th>Defect</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {caseReport.cases.map((c: RunCaseRow) => (
                  <Fragment key={c.case_id}>
                    <tr>
                      <td className="mono">{c.case_id}</td>
                      <td>
                        {c.title || '—'}
                        {c.weak_assertions ? ' (weak — expected inferred)' : ''}
                        {c.expected_confirmed ? ' (expected user-confirmed)' : ''}
                      </td>
                      <td className="mono">{c.use_case_id || '—'}</td>
                      <td>
                        {[c.type, c.level, c.technique].filter(Boolean).join(' / ') || '—'}
                      </td>
                      <td>
                        <StatusBadge status={c.verdict} />
                      </td>
                      <td>{c.expected_result || '—'}</td>
                      <td>{c.actual || c.reason || '—'}</td>
                      <td>
                        {c.duration_seconds != null
                          ? `${c.duration_seconds.toFixed(2)}s`
                          : '—'}
                      </td>
                      <td>
                        {c.defect_id ? (
                          <Link
                            to={`/defects?project=${encodeURIComponent(caseReport.project_id)}&defect=${encodeURIComponent(c.defect_id)}`}
                          >
                            {c.defect_id}
                          </Link>
                        ) : (
                          '—'
                        )}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-sm"
                          aria-expanded={expandedCase === c.case_id}
                          onClick={() =>
                            setExpandedCase(expandedCase === c.case_id ? null : c.case_id)
                          }
                        >
                          {expandedCase === c.case_id ? 'Hide' : 'Detail'}
                        </button>
                      </td>
                    </tr>
                    {expandedCase === c.case_id ? (
                      <tr>
                        <td colSpan={10}>
                          {c.preconditions.map((pre) => (
                            <p key={pre}>Precondition: {pre}</p>
                          ))}
                          <ol>
                            {c.steps.map((step, i) => (
                              <li key={i}>
                                {step.action}
                                {step.input ? ` — input: ${step.input}` : ''}
                              </li>
                            ))}
                          </ol>
                          <p>
                            Expected: {c.expected_result || 'not recorded'} (
                            {c.expected_source || 'unknown'}
                            {c.expected_confirmed ? ', user-confirmed' : ''})
                          </p>
                          <p>Actual: {c.actual || 'not recorded'}</p>
                          {c.reason ? <p>Reason: {c.reason}</p> : null}
                          {c.weak_reason ? <p>{c.weak_reason}</p> : null}
                          {c.failure_detail ? <pre>{c.failure_detail}</pre> : null}
                          {c.selection_reasons.length > 0 ? (
                            <p>Selected: {c.selection_reasons.join('; ')}</p>
                          ) : null}
                          <p className="mono">
                            Node: {c.node_id || '—'} · Check: {c.check_id || '—'}
                          </p>
                          {c.evidence.length > 0 ? (
                            <ul>
                              {c.evidence.map((ev, i) => (
                                <li key={i} className="mono">
                                  {ev.citation}
                                </li>
                              ))}
                            </ul>
                          ) : null}
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </div>

      <div className="card">
        <h2>Mutation</h2>
        {mutation?.measured ? (
          <>
            <p>
              Mutation score: <strong>{mutation.mutation_score_label}</strong>{' '}
              (killed={mutation.counts?.killed ?? 0}, survived=
              {mutation.counts?.survived ?? 0}, timeout=
              {mutation.counts?.timeout ?? 0}, no_coverage=
              {mutation.counts?.no_coverage ?? 0})
            </p>
            {(mutation.per_file || []).map((row) => (
              <p key={row.file} className="mono">
                {row.file}: killed={row.killed} survived={row.survived} score=
                {row.mutation_score == null
                  ? 'not measured'
                  : `${(row.mutation_score * 100).toFixed(1)}%`}
              </p>
            ))}
            <h3>Survivors ({mutation.survivors?.length ?? 0})</h3>
            {(mutation.survivors || []).map((m) => (
              <p key={m.id} className="mono">
                {m.file}:{m.line} {m.operator} {m.original} {'->'} {m.mutated}
                {m.suggested_case_id ? ` suggested case ${m.suggested_case_id}` : ''}
              </p>
            ))}
          </>
        ) : (
          <p>
            Mutation score: not measured. Plan with technique{' '}
            <span className="mono">mutation</span> (unit/integration), approve,
            and run to measure test strength.
          </p>
        )}
      </div>

      <div className="card">
        <h2>Protocol &amp; Async</h2>
        {protocol?.measured || asyncResults?.measured ? (
          <>
            {(protocol?.summary_lines || []).map((line) => (
              <p key={line}>{line}</p>
            ))}
            {(asyncResults?.summary_lines || []).map((line) => (
              <p key={line}>{line}</p>
            ))}
            {[
              ...Object.values(protocol?.protocols || {}).flatMap(
                (group) => group.results || [],
              ),
              ...(asyncResults?.async.results || []),
            ].map((result: ProtocolAsyncResult) => (
              <div key={`${result.kind}:${result.id}`}>
                <h3>
                  {result.kind}: {result.name} ({result.id}) — {result.status}
                </h3>
                {result.expected_source === 'inferred' &&
                !result.expected_confirmed ? (
                  <p>Expected result: inferred, not user-confirmed</p>
                ) : null}
                {(result.assertions || []).map((assertion, i) => (
                  <p key={i} className="mono">
                    [{assertion.passed ? 'PASS' : 'FAIL'}] {assertion.name}: expected{' '}
                    {JSON.stringify(assertion.expected)} actual{' '}
                    {JSON.stringify(assertion.actual)}
                    {assertion.message ? ` — ${assertion.message}` : ''}
                  </p>
                ))}
                {result.schema_diff?.length ? (
                  <p>
                    GraphQL schema breaking changes:{' '}
                    {result.schema_diff.join('; ')}
                  </p>
                ) : null}
                {result.soap_fault ? <p>SOAP Fault: {result.soap_fault}</p> : null}
                {result.polling ? (
                  <p>
                    Polling: {result.polling.attempts} attempts,{' '}
                    {result.polling.elapsed_seconds}s /{' '}
                    {result.polling.timeout_seconds}s; last observed:{' '}
                    {JSON.stringify(result.polling.last_observed)}
                  </p>
                ) : null}
                {result.first_error ? <p>First error: {result.first_error}</p> : null}
                {result.unsupported_reason ? (
                  <p>Unsupported: {result.unsupported_reason}</p>
                ) : null}
              </div>
            ))}
          </>
        ) : (
          <p>
            No protocol/async results in this run. Plan with protocol/async
            spec files, approve, and run.
          </p>
        )}
      </div>


      <div className="card">
        <h2>DB / AuthZ / Load / DAST / IaC</h2>
        {m5d?.measured ? (
          <>
            {(m5d.summary_lines || []).map((line) => (
              <p key={line}>{line}</p>
            ))}
            {Object.values(m5d.groups || {}).flatMap((g) => g.results || []).map((result) => (
              <div key={`${result.kind}:${result.id}`}>
                <h3>{result.kind}: {result.name} ({result.id}) — {result.status}</h3>
                {result.first_error ? <p>First error: {result.first_error}</p> : null}
              </div>
            ))}
          </>
        ) : (
          <p>No DB/AuthZ/load/DAST/IaC results in this run. Plan with
            db/authz/load/dast spec files or IaC, approve, and run.</p>
        )}
      </div>

      <div className="card">
        <h2>Mobile</h2>
        {mobile?.measured ? (
          <>
            {(mobile.summary_lines || []).map((line) => (
              <p key={line}>{line}</p>
            ))}
            {Object.values(mobile.groups || {}).flatMap((g) => g.results || []).map((result) => (
              <div key={`${result.kind}:${result.id}`}>
                <h3>{result.kind}: {result.name} ({result.id}) — {result.status}</h3>
                {result.first_error ? <p>First error: {result.first_error}</p> : null}
              </div>
            ))}
          </>
        ) : (
          <p>No mobile results in this run. Plan with a --mobile-check spec
            file, approve, and run. iOS is unsupported without macOS + Xcode.</p>
        )}
      </div>

      <div className="card">
        <h2>Mocks</h2>
        {runMocks?.mocks ? (
          <>
            <p>
              {runMocks.mocks.runtime_label || 'Mock sidecars'} — journal{' '}
              {runMocks.mocks.journal.length} call(s), unstubbed{' '}
              {runMocks.mocks.unstubbed.length}, verified{' '}
              {String(runMocks.mocks.verified)}
            </p>
            {runMocks.mocks.findings.map((finding) => (
              <p key={finding} role="alert">
                {finding}
              </p>
            ))}
            {runMocks.mocks.journal.map((entry, i) => (
              <p key={i} className="mono">
                {entry.service} {entry.method} {entry.path} {'->'} {entry.status}
                {entry.unstubbed ? ' (unstubbed)' : ''}
              </p>
            ))}
          </>
        ) : (
          <p>{runMocks?.notice || 'This run did not use mock sidecars.'}</p>
        )}
      </div>
    </div>
  );
}
