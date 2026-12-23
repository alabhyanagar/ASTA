import { FormEvent, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { ProjectSummary } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { Modal } from '../components/Modal';
import { StatusBadge } from '../components/StatusBadge';

const ALL_SCOPES = ['unit', 'integration', 'api', 'ui', 'accessibility', 'security'];

export function ProjectsPage() {
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [intakeOpen, setIntakeOpen] = useState(false);

  const [pathOrUrl, setPathOrUrl] = useState('');
  const [blackBox, setBlackBox] = useState(false);
  const [confirmOwnership, setConfirmOwnership] = useState(false);
  const [scopeTypes, setScopeTypes] = useState<string[]>(['unit']);
  const [riskApproval, setRiskApproval] = useState<'low' | 'medium' | 'high'>('high');
  const [intakeError, setIntakeError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);

  const loadProjects = async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await apiRequest<{ projects: ProjectSummary[] }>('/api/v1/projects');
      setProjects(resp.projects);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadProjects();
  }, []);

  const toggleScope = (scope: string) => {
    setScopeTypes((prev) =>
      prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope],
    );
  };

  const onCreate = async (e: FormEvent) => {
    e.preventDefault();
    setIntakeError(null);
    setSubmitting(true);
    try {
      await apiRequest<ProjectSummary>('/api/v1/projects', {
        method: 'POST',
        body: JSON.stringify({
          path_or_url: pathOrUrl.trim(),
          black_box: blackBox,
          confirm_ownership: confirmOwnership,
          scope_types: scopeTypes,
          risk_approval: riskApproval,
        }),
      });
      setIntakeOpen(false);
      setPathOrUrl('');
      setBlackBox(false);
      setConfirmOwnership(false);
      await loadProjects();
    } catch (err) {
      setIntakeError(err);
    } finally {
      setSubmitting(false);
    }
  };

  const visible = projects.filter((p) => {
    if (!query.trim()) return true;
    const q = query.toLowerCase();
    return (
      p.name.toLowerCase().includes(q) ||
      p.id.toLowerCase().includes(q) ||
      (p.target_url || '').toLowerCase().includes(q)
    );
  });

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Projects</h1>
          <p className="page-subtitle">Register local repositories or authorized black-box URLs.</p>
        </div>
        <button type="button" className="btn btn-primary" onClick={() => setIntakeOpen(true)}>
          Add project
        </button>
      </div>

      <ErrorBanner error={error} />

      <div className="card">
        <div className="field" style={{ maxWidth: 360 }}>
          <label htmlFor="project-search">Filter projects</label>
          <input
            id="project-search"
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search by name, ID, or target URL..."
          />
        </div>

        {loading ? (
          <p>Loading projects…</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Mode</th>
                  <th>Scope</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((p) => (
                  <tr key={p.id}>
                    <td>
                      <Link to={`/projects/${encodeURIComponent(p.id)}`}>
                        <strong>{p.name}</strong>
                      </Link>
                      <div className="mono" style={{ fontSize: '0.78rem', color: 'var(--ink-muted)' }}>
                        {p.id}
                      </div>
                    </td>
                    <td>{p.intake_mode}</td>
                    <td>{p.scope_types.join(', ') || 'none'}</td>
                    <td>
                      <StatusBadge status={p.status} />
                    </td>
                    <td>
                      <div className="row-actions">
                        <Link className="btn btn-sm" to={`/projects/${encodeURIComponent(p.id)}`}>
                          Profile
                        </Link>
                        <Link className="btn btn-sm" to={`/projects/${encodeURIComponent(p.id)}/plans`}>
                          Plans
                        </Link>
                      </div>
                    </td>
                  </tr>
                ))}
                {visible.length === 0 && (
                  <tr>
                    <td colSpan={5}>No projects registered yet.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <Modal title="Add project" open={intakeOpen} onClose={() => setIntakeOpen(false)}>
        <ErrorBanner error={intakeError} />
        <form onSubmit={(e) => void onCreate(e)}>
          <div className="checkbox-row">
            <input
              id="intake-black-box"
              type="checkbox"
              checked={blackBox}
              onChange={(e) => setBlackBox(e.target.checked)}
            />
            <label htmlFor="intake-black-box">Black-box HTTP(S) target URL</label>
          </div>

          <div className="field">
            <label htmlFor="intake-path">
              {blackBox ? 'Target URL (http/https)' : 'Local folder path'}
            </label>
            <input
              id="intake-path"
              type="text"
              value={pathOrUrl}
              onChange={(e) => setPathOrUrl(e.target.value)}
              placeholder={blackBox ? 'https://example.test' : 'D:\\path\\to\\project'}
              required
            />
          </div>

          <fieldset style={{ border: '1px solid var(--border)', borderRadius: 6, padding: 12, marginBottom: 12 }}>
            <legend style={{ fontWeight: 600, fontSize: '0.86rem' }}>Scope types</legend>
            <div className="row-actions">
              {ALL_SCOPES.map((scope) => (
                <label key={scope} className="checkbox-row" style={{ marginBottom: 0 }}>
                  <input
                    type="checkbox"
                    checked={scopeTypes.includes(scope)}
                    onChange={() => toggleScope(scope)}
                  />
                  {scope}
                </label>
              ))}
            </div>
          </fieldset>

          <div className="field">
            <label htmlFor="intake-risk">Risk approval ceiling</label>
            <select
              id="intake-risk"
              value={riskApproval}
              onChange={(e) => setRiskApproval(e.target.value as 'low' | 'medium' | 'high')}
            >
              <option value="low">low</option>
              <option value="medium">medium</option>
              <option value="high">high</option>
            </select>
          </div>

          <div className="checkbox-row">
            <input
              id="intake-ownership"
              type="checkbox"
              checked={confirmOwnership}
              onChange={(e) => setConfirmOwnership(e.target.checked)}
            />
            <label htmlFor="intake-ownership">
              I confirm ownership/authorization to test this target
            </label>
          </div>

          <div className="row-actions" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
            <button type="button" className="btn" onClick={() => setIntakeOpen(false)}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={submitting}>
              {submitting ? 'Registering…' : 'Register project'}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
