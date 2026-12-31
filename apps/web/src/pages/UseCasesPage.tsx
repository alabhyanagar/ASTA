import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { ProjectSummary, UseCase, UseCaseBundle } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/StatusBadge';

export function UseCasesPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState(searchParams.get('project') || '');
  const [bundle, setBundle] = useState<UseCaseBundle | null>(null);
  const [selected, setSelected] = useState<UseCase | null>(null);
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

  const load = async (id: string) => {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const resp = await apiRequest<UseCaseBundle>(
        `/api/v1/projects/${encodeURIComponent(id)}/usecases`,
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
      const resp = await apiRequest<UseCaseBundle>(path, { method: 'POST', body: '{}' });
      setBundle(resp);
      setSelected(null);
    } catch (err) {
      setError(err);
    }
  };

  const base = `/api/v1/projects/${encodeURIComponent(projectId)}`;

  return (
    <div>
      <h1>Use Cases</h1>
      <p>Evidence-cited use cases extracted from the codebase. Approve before test design.</p>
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
          onClick={() => void act(`${base}/understand`)}
        >
          Run understand
        </button>{' '}
        <button
          type="button"
          className="btn btn-sm"
          disabled={!bundle || bundle.count === 0}
          onClick={() => void act(`${base}/usecases/approve-all`)}
        >
          Approve all
        </button>
        {bundle?.notice ? <p>{bundle.notice}</p> : null}
        {loading ? <p>Loading…</p> : null}
        {bundle && bundle.count === 0 && !loading ? (
          <p>No use cases yet. Run understand to extract them.</p>
        ) : null}
        {bundle && bundle.count > 0 ? (
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Title</th>
                <th>Actor</th>
                <th>Confidence</th>
                <th>Status</th>
                <th>Evidence</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {bundle.use_cases.map((uc) => (
                <tr key={uc.id}>
                  <td>{uc.id}</td>
                  <td>
                    {uc.title}
                    {uc.stale ? ' (stale — re-review)' : ''}
                  </td>
                  <td>{uc.actor}</td>
                  <td>{uc.confidence}</td>
                  <td>
                    <StatusBadge status={uc.status} />
                  </td>
                  <td>{uc.evidence.length}</td>
                  <td>
                    <button type="button" className="btn btn-sm" onClick={() => setSelected(uc)}>
                      Detail
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void act(`${base}/usecases/${uc.id}/approve`)}
                    >
                      Approve
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void act(`${base}/usecases/${uc.id}/reject`)}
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
      {selected ? (
        <div className="card">
          <h2>
            {selected.id}: {selected.title}
          </h2>
          <p>{selected.goal}</p>
          {selected.flows.map((f) => (
            <p key={f}>Flow: {f}</p>
          ))}
          {selected.alternate_flows.map((f) => (
            <p key={f}>Alternate: {f}</p>
          ))}
          {selected.preconditions.map((f) => (
            <p key={f}>Precondition: {f}</p>
          ))}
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
