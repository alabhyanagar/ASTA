import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { ProjectSummary, TestCaseBundle, TestCaseItem } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/StatusBadge';

export function TestCasesPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState(searchParams.get('project') || '');
  const [bundle, setBundle] = useState<TestCaseBundle | null>(null);
  const [selected, setSelected] = useState<TestCaseItem | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [typeFilter, setTypeFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [executionFilter, setExecutionFilter] = useState('');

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

  const load = async (id: string) => {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const resp = await apiRequest<TestCaseBundle>(
        `/api/v1/projects/${encodeURIComponent(id)}/cases`,
      );
      setBundle(resp);
      setSelected(null);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (projectId) {
      setSearchParams({ project: projectId });
      void load(projectId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const act = async (path: string) => {
    setError(null);
    try {
      const resp = await apiRequest<TestCaseBundle>(path, { method: 'POST', body: '{}' });
      setBundle(resp);
      setSelected(null);
    } catch (err) {
      setError(err);
    }
  };

  const base = `/api/v1/projects/${encodeURIComponent(projectId)}`;
  const cases = (bundle?.cases ?? []).filter(
    (c) =>
      (!typeFilter || c.type === typeFilter) &&
      (!statusFilter || c.status === statusFilter) &&
      (!executionFilter || c.execution === executionFilter),
  );
  const manualCases = cases.filter((c) => c.execution === 'manual');

  return (
    <div>
      <h1>Test Cases</h1>
      <p>
        Structured test cases designed from approved use cases. Manual cases are a
        checklist — never fake-automated.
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
        <button
          type="button"
          className="btn btn-sm"
          disabled={!projectId || loading}
          onClick={() => void act(`${base}/cases/generate`)}
        >
          Generate cases
        </button>{' '}
        <button
          type="button"
          className="btn btn-sm"
          disabled={!bundle || bundle.count === 0}
          onClick={() => void act(`${base}/cases/approve-all`)}
        >
          Approve all
        </button>
        {bundle?.notice ? <p>{bundle.notice}</p> : null}
        {bundle && bundle.count > 0 ? (
          <p>
            Selection: types={bundle.selection.types.join(',')} techniques=
            {bundle.selection.techniques.join(',')}
            {bundle.selection.proposed ? ' (proposed by ASTA)' : ''} —{' '}
            {bundle.approved_count} approved, {bundle.manual_count} manual
          </p>
        ) : null}
        <label>
          Type{' '}
          <input value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)} />
        </label>{' '}
        <label>
          Status{' '}
          <input value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} />
        </label>{' '}
        <label>
          Execution{' '}
          <select
            value={executionFilter}
            onChange={(e) => setExecutionFilter(e.target.value)}
          >
            <option value="">all</option>
            <option value="automated">automated</option>
            <option value="manual">manual</option>
          </select>
        </label>
        {loading ? <p>Loading…</p> : null}
        {bundle && bundle.count === 0 && !loading ? (
          <p>No test cases yet. Approve use cases, then generate cases.</p>
        ) : null}
        {cases.length > 0 ? (
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Title</th>
                <th>Use Case</th>
                <th>Type</th>
                <th>Level</th>
                <th>Technique</th>
                <th>Execution</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {cases.map((c) => (
                <tr key={c.id}>
                  <td>{c.id}</td>
                  <td>
                    {c.title}
                    {c.expected_source === 'inferred' ? ' (expected: inferred)' : ''}
                    {c.stale ? ' (stale — re-review)' : ''}
                  </td>
                  <td>{c.use_case_id}</td>
                  <td>{c.type}</td>
                  <td>{c.level}</td>
                  <td>{c.technique}</td>
                  <td>{c.execution}</td>
                  <td>
                    <StatusBadge status={c.status} />
                  </td>
                  <td>
                    <button type="button" className="btn btn-sm" onClick={() => setSelected(c)}>
                      Detail
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void act(`${base}/cases/${c.id}/approve`)}
                    >
                      Approve
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void act(`${base}/cases/${c.id}/reject`)}
                    >
                      Reject
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
      </div>
      {manualCases.length > 0 ? (
        <div className="card">
          <h2>Manual checklist</h2>
          <ul>
            {manualCases.map((c) => (
              <li key={c.id}>
                {c.id}: {c.title} [{c.status}]
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {selected ? (
        <div className="card">
          <h2>
            {selected.id}: {selected.title}
          </h2>
          <p>
            {selected.type} / {selected.level} / {selected.technique} / {selected.box}-box /{' '}
            {selected.execution}
          </p>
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
            Expected: {selected.expected_result} ({selected.expected_source})
          </p>
          <h3>Evidence</h3>
          <ul>
            {selected.evidence.map((ev, i) => (
              <li key={i} className="mono">
                {ev.citation}
                {ev.symbol ? ` (${ev.symbol})` : ''}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
