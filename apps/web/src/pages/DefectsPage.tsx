import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { DefectItem, DefectList, ProjectSummary } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/StatusBadge';

const SEVERITIES = ['critical', 'high', 'medium', 'low'];
const STATUSES = ['open', 'retest_passed', 'still_failing', 'closed'];

function downloadMarkdown(filename: string, content: string) {
  const blob = new Blob([content], { type: 'text/markdown;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export function DefectsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState(searchParams.get('project') || '');
  const [bundle, setBundle] = useState<DefectList | null>(null);
  const [selected, setSelected] = useState<DefectItem | null>(null);
  const [statusFilter, setStatusFilter] = useState('');
  const [severityChoice, setSeverityChoice] = useState('high');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    apiRequest<{ projects: ProjectSummary[] }>('/api/v1/projects')
      .then((resp) => {
        setProjects(resp.projects);
        if (!projectId && resp.projects.length > 0) {
          setProjectId(resp.projects[0].id);
        }
      })
      .catch(setError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const load = async (id: string, status: string) => {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const query = status ? `?status=${encodeURIComponent(status)}` : '';
      const resp = await apiRequest<DefectList>(
        `/api/v1/projects/${encodeURIComponent(id)}/defects${query}`,
      );
      setBundle(resp);
      const wanted = searchParams.get('defect');
      const next =
        resp.defects.find((d) => d.id === wanted) ||
        resp.defects.find((d) => d.id === selected?.id) ||
        null;
      setSelected(next);
      if (next) setSeverityChoice(next.effective_severity);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (projectId) {
      const params: Record<string, string> = { project: projectId };
      const defect = searchParams.get('defect');
      if (defect) params.defect = defect;
      setSearchParams(params);
      void load(projectId, statusFilter);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, statusFilter]);

  const base = `/api/v1/projects/${encodeURIComponent(projectId)}/defects`;

  const act = async (path: string, body: Record<string, unknown> = {}) => {
    setError(null);
    try {
      const resp = await apiRequest<{ defect: DefectItem }>(path, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      setSelected(resp.defect);
      setSeverityChoice(resp.defect.effective_severity);
      await load(projectId, statusFilter);
      setSelected(resp.defect);
    } catch (err) {
      setError(err);
    }
  };

  const exportAll = () => {
    if (!bundle) return;
    const combined = [
      bundle.index_markdown,
      ...bundle.defects.map((d) => d.markdown),
    ].join('\n---\n\n');
    downloadMarkdown('defects.md', combined);
  };

  const defects = bundle?.defects ?? [];

  return (
    <div>
      <h1>Defects</h1>
      <p>
        Case-linked defect reports from failed/error test cases. Severity is a
        deterministic suggestion until you confirm it; closing a defect is
        always your explicit action — a later pass never auto-closes it
        (use <span className="mono">asta retest</span> to verify a fix).
      </p>
      <ErrorBanner error={error} />
      <div className="card">
        <label>
          Project{' '}
          <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>{' '}
        <label>
          Status{' '}
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">all</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>{' '}
        <button
          type="button"
          className="btn btn-sm"
          disabled={!bundle || bundle.count === 0}
          onClick={exportAll}
        >
          Export all (.md)
        </button>
        {loading ? <p>Loading…</p> : null}
        {bundle?.notice ? <p>{bundle.notice}</p> : null}
        {bundle && bundle.count > 0 ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Defect</th>
                  <th>Status</th>
                  <th>Severity</th>
                  <th>Case</th>
                  <th>Title</th>
                  <th>Last seen</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {defects.map((d) => (
                  <tr key={d.id}>
                    <td className="mono">{d.id}</td>
                    <td>
                      <StatusBadge status={d.status} />
                    </td>
                    <td>
                      {d.effective_severity}{' '}
                      {d.severity_confirmed ? '(user-confirmed)' : '(suggested)'}
                    </td>
                    <td className="mono">
                      {d.case_id}
                      {d.use_case_id ? ` (${d.use_case_id})` : ''}
                    </td>
                    <td>{d.title}</td>
                    <td className="mono">{d.last_seen_run}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setSelected(d);
                          setSeverityChoice(d.effective_severity);
                        }}
                      >
                        Detail
                      </button>{' '}
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => downloadMarkdown(`${d.id}.md`, d.markdown)}
                      >
                        Export .md
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </div>
      {selected ? (
        <div className="card">
          <h2>
            {selected.id} — {selected.title}
          </h2>
          <p>
            Status: <StatusBadge status={selected.status} /> · Severity:{' '}
            {selected.effective_severity}{' '}
            {selected.severity_confirmed
              ? '(user-confirmed)'
              : `(suggested: ${selected.severity_suggestion})`}{' '}
            · Case: {selected.case_id}
            {selected.use_case_id ? ` (use case ${selected.use_case_id})` : ''}
          </p>
          <h3>Steps to reproduce</h3>
          {selected.preconditions.map((p) => (
            <p key={p}>Precondition: {p}</p>
          ))}
          <ol>
            {selected.steps.map((s, i) => (
              <li key={i}>
                {s.action}
                {s.input ? ` — input: ${s.input}` : ''}
              </li>
            ))}
          </ol>
          <p>
            Expected: {selected.expected || 'not recorded'} (
            {selected.expected_source || 'unknown'}
            {selected.expected_confirmed ? ', user-confirmed' : ''})
          </p>
          <p>Actual: {selected.actual || 'not recorded'}</p>
          {selected.failure_detail ? <pre>{selected.failure_detail}</pre> : null}
          <h3>Environment</h3>
          <p className="mono">
            Run {selected.environment.run_id} · Plan{' '}
            {selected.environment.plan_name || 'not recorded'} · Check{' '}
            {selected.environment.check_id || 'not recorded'} · ASTA{' '}
            {selected.environment.asta_version || 'not recorded'}
          </p>
          {selected.evidence_refs.length > 0 ? (
            <ul>
              {selected.evidence_refs.map((ref) => (
                <li key={ref} className="mono">
                  {ref}
                </li>
              ))}
            </ul>
          ) : null}
          <h3>History</h3>
          <ul>
            {selected.history.map((h, i) => (
              <li key={i}>
                {h.timestamp} run {h.run_id}: {h.verdict}
                {h.note ? ` — ${h.note}` : ''}
              </li>
            ))}
          </ul>
          <div className="row-actions">
            <label>
              Confirm severity{' '}
              <select
                value={severityChoice}
                onChange={(e) => setSeverityChoice(e.target.value)}
              >
                {SEVERITIES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() =>
                void act(`${base}/${selected.id}/severity`, {
                  severity: severityChoice,
                })
              }
            >
              Confirm severity
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={selected.status === 'closed'}
              onClick={() => void act(`${base}/${selected.id}/close`)}
            >
              Close defect
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() =>
                downloadMarkdown(`${selected.id}.md`, selected.markdown)
              }
            >
              Export .md
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
