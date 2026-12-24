import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { ProjectSummary } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { Modal } from '../components/Modal';
import { StatusBadge } from '../components/StatusBadge';

interface ProfileResponse {
  project_id: string;
  project_name: string;
  intake_mode: string;
  target_url: string | null;
  inspection: {
    detected_type?: string;
    frameworks?: string[];
    manifests?: string[];
    test_commands?: string[];
    unknown_facts?: string[];
  };
  crawled_pages: Array<{ url: string; status_code?: number | null; title?: string }>;
}

export function ProjectDetailPage() {
  const { projectId = '' } = useParams();
  const navigate = useNavigate();
  const [project, setProject] = useState<ProjectSummary | null>(null);
  const [profile, setProfile] = useState<ProfileResponse | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [inspecting, setInspecting] = useState(false);
  const [crawl, setCrawl] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  const load = async () => {
    setError(null);
    try {
      const [proj, prof] = await Promise.all([
        apiRequest<ProjectSummary>(`/api/v1/projects/${encodeURIComponent(projectId)}`),
        apiRequest<ProfileResponse>(`/api/v1/projects/${encodeURIComponent(projectId)}/profile`),
      ]);
      setProject(proj);
      setProfile(prof);
    } catch (err) {
      setError(err);
    }
  };

  useEffect(() => {
    setProject(null);
    setProfile(null);
    setError(null);
    void load();
  }, [projectId]);

  const onInspect = async () => {
    setInspecting(true);
    setError(null);
    try {
      await apiRequest(`/api/v1/projects/${encodeURIComponent(projectId)}/inspections`, {
        method: 'POST',
        body: JSON.stringify({ crawl, include_context: true }),
      });
      await load();
    } catch (err) {
      setError(err);
    } finally {
      setInspecting(false);
    }
  };

  const onArchive = async () => {
    if (!window.confirm('Archive this project? You can reactivate it afterwards.')) return;
    setError(null);
    try {
      await apiRequest(`/api/v1/projects/${encodeURIComponent(projectId)}/archive`, {
        method: 'POST',
      });
      await load();
    } catch (err) {
      setError(err);
    }
  };

  const onReactivate = async () => {
    setError(null);
    try {
      await apiRequest(`/api/v1/projects/${encodeURIComponent(projectId)}`, {
        method: 'PATCH',
        body: JSON.stringify({ status: 'active' }),
      });
      await load();
    } catch (err) {
      setError(err);
    }
  };

  const onDelete = async () => {
    setError(null);
    try {
      await apiRequest(`/api/v1/projects/${encodeURIComponent(projectId)}?confirm=true`, {
        method: 'DELETE',
      });
      navigate('/projects', { replace: true });
    } catch (err) {
      setError(err);
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>{project?.name || 'Project'}</h1>
          <p className="page-subtitle mono">
            {project?.id} {project ? `• ${project.source_path}` : ''}
          </p>
        </div>
        <div className="row-actions">
          <Link className="btn btn-primary" to={`/projects/${encodeURIComponent(projectId)}/plans`}>
            Plans &amp; Approvals
          </Link>
          {project?.status === 'archived' ? (
            <button type="button" className="btn" onClick={() => void onReactivate()}>
              Reactivate
            </button>
          ) : (
            <button type="button" className="btn" onClick={() => void onArchive()}>
              Archive
            </button>
          )}
          <button type="button" className="btn btn-danger" onClick={() => setDeleteOpen(true)}>
            Delete state
          </button>
        </div>
      </div>

      <ErrorBanner error={error} />

      {project && (
        <div className="card">
          <div className="row-actions" style={{ justifyContent: 'space-between' }}>
            <div>
              <StatusBadge status={project.status} />{' '}
              <span style={{ marginLeft: 8 }}>Scope: {project.scope_types.join(', ') || 'none'}</span>
              {project.target_url && (
                <div className="mono" style={{ marginTop: 4 }}>
                  Target: {project.target_url}
                </div>
              )}
            </div>
            <div className="row-actions">
              {project.intake_mode === 'black_box' && (
                <label className="checkbox-row" style={{ marginBottom: 0 }}>
                  <input type="checkbox" checked={crawl} onChange={(e) => setCrawl(e.target.checked)} />
                  Crawl live pages
                </label>
              )}
              <button type="button" className="btn" disabled={inspecting} onClick={() => void onInspect()}>
                {inspecting ? 'Inspecting…' : 'Run inspection'}
              </button>
            </div>
          </div>
        </div>
      )}

      {profile && (
        <div className="card">
          <h2>Detected Profile</h2>
          <p>
            <strong>Language:</strong> {profile.inspection.detected_type || 'unknown'} |{' '}
            <strong>Frameworks:</strong> {(profile.inspection.frameworks || []).join(', ') || 'none'} |{' '}
            <strong>Manifests:</strong> {(profile.inspection.manifests || []).join(', ') || 'none'}
          </p>
          {(profile.inspection.unknown_facts || []).length > 0 && (
            <>
              <h3>Unknown facts</h3>
              <ul>
                {(profile.inspection.unknown_facts || []).map((fact, idx) => (
                  <li key={idx}>{fact}</li>
                ))}
              </ul>
            </>
          )}
          {profile.crawled_pages.length > 0 && (
            <>
              <h3>Crawled pages ({profile.crawled_pages.length})</h3>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>URL</th>
                      <th>Status</th>
                      <th>Title</th>
                    </tr>
                  </thead>
                  <tbody>
                    {profile.crawled_pages.map((pg) => (
                      <tr key={pg.url}>
                        <td className="mono">{pg.url}</td>
                        <td>{pg.status_code ?? '—'}</td>
                        <td>{pg.title || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      )}

      <Modal title="Delete ASTA project state?" open={deleteOpen} onClose={() => setDeleteOpen(false)}>
        <p>
          This removes ASTA plans, runs, reports, and bindings for <strong>{project?.name}</strong>.
          Target source files are never modified.
        </p>
        <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
          <button type="button" className="btn" onClick={() => setDeleteOpen(false)}>
            Cancel
          </button>
          <button type="button" className="btn btn-danger" onClick={() => void onDelete()}>
            Confirm delete
          </button>
        </div>
      </Modal>
    </div>
  );
}
