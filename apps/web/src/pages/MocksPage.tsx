import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { MockList, MockStub, ProjectSummary } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/StatusBadge';

export function MocksPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState(searchParams.get('project') || '');
  const [bundle, setBundle] = useState<MockList | null>(null);
  const [selected, setSelected] = useState<MockStub | null>(null);
  const [service, setService] = useState('default');
  const [bodyJson, setBodyJson] = useState('');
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
    try {
      const resp = await apiRequest<MockList>(
        `/api/v1/projects/${encodeURIComponent(id)}/mocks`,
      );
      setBundle(resp);
      setSelected((prev) => resp.stubs.find((s) => s.id === prev?.id) || null);
    } catch (err) {
      setError(err);
    }
  };

  useEffect(() => {
    if (projectId) {
      setSearchParams({ project: projectId });
      void load(projectId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const base = `/api/v1/projects/${encodeURIComponent(projectId)}/mocks`;
  const act = async (path: string, body: Record<string, unknown> = {}) => {
    setError(null);
    try {
      const resp = await apiRequest<MockList>(path, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      setBundle(resp);
      setSelected((prev) => resp.stubs.find((s) => s.id === prev?.id) || null);
    } catch (err) {
      setError(err);
    }
  };

  const stubs = bundle?.stubs ?? [];

  return (
    <div>
      <h1>Mocks</h1>
      <p>
        Sandbox-only HTTP service-mock stubs generated deterministically from
        routes/OpenAPI. Bodies flagged <em>inferred</em> are schema-shaped
        guesses — review or edit them, then approve. Approved stubs run only
        inside the isolated sandbox network (egress disabled); unstubbed
        calls are reported in the run journal, never silently passed.
      </p>
      <ErrorBanner error={error} />
      <div className="card">
        <label>
          Project{' '}
          <select
            aria-label="Project"
            value={projectId}
            onChange={(e) => setProjectId(e.target.value)}
          >
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>{' '}
        <label>
          Service{' '}
          <input
            aria-label="Mock service"
            value={service}
            onChange={(e) => setService(e.target.value)}
          />
        </label>{' '}
        <button
          type="button"
          className="btn"
          onClick={() => void act(`${base}/generate`, { service })}
        >
          Generate stubs
        </button>{' '}
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => void act(`${base}/approve-all`)}
        >
          Approve all
        </button>
        {bundle?.notice ? <p>{bundle.notice}</p> : null}
        <p>
          {bundle ? `${bundle.count} stub(s), ${bundle.approved_count} approved` : 'Loading…'}
        </p>
      </div>

      <div className="card">
        <h2>Stubs ({stubs.length})</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Service</th>
                <th>Request</th>
                <th>Response</th>
                <th>Status</th>
                <th>Flags</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {stubs.map((stub) => (
                <tr key={stub.id}>
                  <td className="mono">{stub.id}</td>
                  <td>{stub.service}</td>
                  <td className="mono">
                    {stub.method} {stub.path_pattern}
                  </td>
                  <td>{stub.response_status}</td>
                  <td>
                    <StatusBadge status={stub.status} />
                  </td>
                  <td>
                    {stub.inferred ? 'inferred body ' : ''}
                    {stub.fault_mode !== 'none' ? `fault=${stub.fault_mode} ` : ''}
                    {(stub.redactions || []).length > 0 ? 'redacted' : ''}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        setSelected(stub);
                        setBodyJson(JSON.stringify(stub.response_body ?? {}, null, 2));
                      }}
                    >
                      Review
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void act(`${base}/${stub.id}/approve`)}
                    >
                      Approve
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void act(`${base}/${stub.id}/reject`)}
                    >
                      Reject
                    </button>
                  </td>
                </tr>
              ))}
              {stubs.length === 0 && (
                <tr>
                  <td colSpan={7}>No mock stubs yet. Generate stubs to review them here.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {selected ? (
        <div className="card">
          <h2>
            {selected.id} — {selected.method} {selected.path_pattern}
          </h2>
          <p className="mono">{selected.evidence || selected.source}</p>
          <label>
            Response body (JSON; editing requires re-approval)
            <textarea
              aria-label="Response body JSON"
              rows={8}
              style={{ display: 'block', width: '100%' }}
              value={bodyJson}
              onChange={(e) => setBodyJson(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="btn"
            onClick={() => {
              try {
                void act(`${base}/${selected.id}/edit`, {
                  response_body: JSON.parse(bodyJson) as unknown,
                });
              } catch {
                setError(new Error('Response body is not valid JSON.'));
              }
            }}
          >
            Save edit
          </button>
        </div>
      ) : null}
    </div>
  );
}
