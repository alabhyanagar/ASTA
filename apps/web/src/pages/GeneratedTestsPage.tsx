import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { CodegenBundle, GeneratedTestItem, ProjectSummary } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/StatusBadge';

function strengthLabel(test: GeneratedTestItem): string {
  if (test.assertion_strength === 'weak') return 'weak (inferred)';
  if (test.assertion_strength === 'user_confirmed') return 'user-confirmed';
  return test.assertion_strength;
}

export function GeneratedTestsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState(searchParams.get('project') || '');
  const [bundle, setBundle] = useState<CodegenBundle | null>(null);
  const [selected, setSelected] = useState<GeneratedTestItem | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [confirmApply, setConfirmApply] = useState(false);
  const [applyMessage, setApplyMessage] = useState('');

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
      const resp = await apiRequest<CodegenBundle>(
        `/api/v1/projects/${encodeURIComponent(id)}/codegen`,
      );
      setBundle(resp);
      setSelected(null);
      setConfirmApply(false);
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

  const act = async (path: string, body: unknown = {}) => {
    setError(null);
    try {
      const resp = await apiRequest<CodegenBundle>(path, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      setBundle(resp);
      setSelected(null);
      setConfirmApply(false);
      if (resp.apply) {
        setApplyMessage(
          resp.apply.message ||
            `Applied on branch ${resp.apply.branch} (${resp.apply.commit}).`,
        );
      }
    } catch (err) {
      setError(err);
    }
  };

  const base = `/api/v1/projects/${encodeURIComponent(projectId)}`;
  const tests = bundle?.tests ?? [];

  return (
    <div>
      <h1>Generated Tests</h1>
      <p>
        Test code generated from approved test cases. Generation writes only into
        ASTA&apos;s workspace; nothing enters the target repo until you approve the
        tests, review the diff, and explicitly confirm apply — which writes on a
        new git branch, never your current branch. Weak (inferred) assertions never
        assert an invented expected result.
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
          onClick={() => void act(`${base}/codegen/generate`)}
        >
          Generate code (deterministic)
        </button>{' '}
        <button
          type="button"
          className="btn btn-sm"
          disabled={!bundle || bundle.count === 0}
          onClick={() => void act(`${base}/codegen/approve-all`)}
        >
          Approve all
        </button>
        {bundle?.notice ? <p>{bundle.notice}</p> : null}
        {bundle?.notices.map((notice) => (
          <p key={notice}>{notice}</p>
        ))}
        {bundle && bundle.count > 0 ? (
          <p>
            Mode: {bundle.mode} — {bundle.count} generated, {bundle.approved_count}{' '}
            approved, {bundle.concrete_count} concrete, {bundle.weak_count} weak
            (inferred), {bundle.user_confirmed_count} user-confirmed
            {bundle.content_hash ? (
              <>
                {' '}
                — content hash <span className="mono">{bundle.content_hash}</span>
              </>
            ) : null}
          </p>
        ) : null}
        {bundle?.applied_branch ? (
          <p>
            Applied on branch <span className="mono">{bundle.applied_branch}</span>
            {bundle.applied_commit ? (
              <>
                {' '}
                at <span className="mono">{bundle.applied_commit}</span>
              </>
            ) : null}
            {bundle.pr_url ? (
              <>
                {' '}
                — <a href={bundle.pr_url}>pull request</a>
              </>
            ) : null}
          </p>
        ) : null}
        {applyMessage ? <p>{applyMessage}</p> : null}
        {loading ? <p>Loading…</p> : null}
        {bundle && bundle.count === 0 && !loading ? (
          <p>No generated tests yet. Approve test cases, then generate code.</p>
        ) : null}
        {tests.length > 0 ? (
          <table>
            <thead>
              <tr>
                <th>Case</th>
                <th>Title</th>
                <th>Type</th>
                <th>Generator</th>
                <th>Assertions</th>
                <th>Expected source</th>
                <th>Node</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {tests.map((t) => (
                <tr key={t.case_id}>
                  <td>{t.case_id}</td>
                  <td>{t.title}</td>
                  <td>{t.type}</td>
                  <td>{t.generator}</td>
                  <td>{strengthLabel(t)}</td>
                  <td>{t.expected_source}</td>
                  <td className="mono">{t.node_id}</td>
                  <td>
                    <StatusBadge status={t.status} />
                  </td>
                  <td>
                    <button type="button" className="btn btn-sm" onClick={() => setSelected(t)}>
                      Detail
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void act(`${base}/codegen/${t.case_id}/approve`)}
                    >
                      Approve
                    </button>{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void act(`${base}/codegen/${t.case_id}/reject`)}
                    >
                      Reject
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
        {bundle && bundle.declined.length > 0 ? (
          <div>
            <h2>Declined cases</h2>
            <ul>
              {bundle.declined.map((d) => (
                <li key={d.case_id}>
                  {d.case_id}: {d.reason}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
      {bundle && bundle.diff ? (
        <div className="card">
          <h2>Diff ({bundle.diff_label})</h2>
          <pre className="mono">{bundle.diff}</pre>
          <label>
            <input
              type="checkbox"
              checked={confirmApply}
              onChange={(e) => setConfirmApply(e.target.checked)}
            />{' '}
            I reviewed this diff and confirm applying the approved tests on a new
            git branch in the target repo
          </label>{' '}
          <button
            type="button"
            className="btn btn-sm"
            disabled={!confirmApply || !bundle.content_hash || bundle.approved_count === 0}
            onClick={() =>
              void act(`${base}/codegen/apply`, {
                confirm: true,
                content_hash: bundle.content_hash,
              })
            }
          >
            Apply approved tests
          </button>
          {bundle.approved_count === 0 ? (
            <p>Approve at least one generated test before apply.</p>
          ) : null}
        </div>
      ) : null}
      {selected ? (
        <div className="card">
          <h2>
            {selected.case_id}: {selected.title}
          </h2>
          <p>
            {selected.type} / generator: {selected.generator} / assertions:{' '}
            {strengthLabel(selected)} / expected source: {selected.expected_source}
          </p>
          <p className="mono">{selected.node_id}</p>
          <h3>Concrete inputs</h3>
          <pre className="mono">{JSON.stringify(selected.concrete_inputs, null, 2)}</pre>
          <h3>Assertion plan</h3>
          <ul>
            {selected.assertions.map((a, i) => (
              <li key={i}>
                {a.kind}{a.field ? ` (${a.field})` : ''}{a.value != null ? `: ${JSON.stringify(a.value)}` : ''}
              </li>
            ))}
          </ul>
          <h3>Code</h3>
          <pre className="mono">{selected.code}</pre>
        </div>
      ) : null}
    </div>
  );
}
