import { FormEvent, useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { PlanDetail, PlanSummaryRow } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { Modal } from '../components/Modal';
import { SourceBadge } from '../components/SourceBadge';
import { StatusBadge } from '../components/StatusBadge';

export function PlansPage() {
  const { projectId = '' } = useParams();
  const navigate = useNavigate();
  const [plans, setPlans] = useState<PlanSummaryRow[]>([]);
  const [selectedPlan, setSelectedPlan] = useState<PlanDetail | null>(null);
  const [error, setError] = useState<unknown>(null);

  const [scopeInput, setScopeInput] = useState('unit');
  const [planName, setPlanName] = useState('');
  const [mutation, setMutation] = useState(false);
  const [mutationPaths, setMutationPaths] = useState('');
  const [mutationMaxMutants, setMutationMaxMutants] = useState(200);
  const [protocolChecks, setProtocolChecks] = useState('');
  const [asyncChecks, setAsyncChecks] = useState('');
  const [dbChecks, setDbChecks] = useState('');
  const [authzChecks, setAuthzChecks] = useState('');
  const [loadChecks, setLoadChecks] = useState('');
  const [dastChecks, setDastChecks] = useState('');
  const [iac, setIac] = useState(false);
  const [requiresMocks, setRequiresMocks] = useState('');
  const [mockExpect, setMockExpect] = useState('');
  const [mockRuntime, setMockRuntime] = useState('builtin');
  const [creating, setCreating] = useState(false);

  const [approveOpen, setApproveOpen] = useState(false);
  const [confirmHash, setConfirmHash] = useState(false);
  const [approving, setApproving] = useState(false);
  const [modalError, setModalError] = useState<unknown>(null);

  const [launchOpen, setLaunchOpen] = useState(false);
  const [maxWorkers, setMaxWorkers] = useState(1);
  const [failFast, setFailFast] = useState(false);
  const [runName, setRunName] = useState('');

  const loadPlans = async (resetSelection = false) => {
    setError(null);
    try {
      const resp = await apiRequest<{ plans: PlanSummaryRow[] }>(
        `/api/v1/projects/${encodeURIComponent(projectId)}/plans`,
      );
      setPlans(resp.plans);
      if (resp.plans.length > 0 && (resetSelection || !selectedPlan)) {
        const latest = resp.plans[resp.plans.length - 1];
        const detail = await apiRequest<PlanDetail>(
          `/api/v1/projects/${encodeURIComponent(projectId)}/plans/${latest.plan_revision}`,
        );
        setSelectedPlan(detail);
      } else if (resp.plans.length === 0) {
        setSelectedPlan(null);
      }
    } catch (err) {
      setError(err);
    }
  };

  useEffect(() => {
    setPlans([]);
    setSelectedPlan(null);
    setApproveOpen(false);
    setLaunchOpen(false);
    setModalError(null);
    void loadPlans(true);
  }, [projectId]);

  const inspectRevision = async (rev: number) => {
    setError(null);
    try {
      const detail = await apiRequest<PlanDetail>(
        `/api/v1/projects/${encodeURIComponent(projectId)}/plans/${rev}`,
      );
      setSelectedPlan(detail);
    } catch (err) {
      setError(err);
    }
  };

  const onCreatePlan = async (e: FormEvent) => {
    e.preventDefault();
    setCreating(true);
    setError(null);
    try {
      const scopeTypes = scopeInput
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await apiRequest<{ plan_revision?: number }>(
        `/api/v1/projects/${encodeURIComponent(projectId)}/plans`,
        {
          method: 'POST',
          body: JSON.stringify({
            scope_types: scopeTypes,
            plan_name: planName.trim() || undefined,
            no_ai: true,
            ...(() => {
              const techniques = [
                ...(mutation ? ['mutation'] : []),
                ...(protocolChecks.trim() ? ['protocol'] : []),
                ...(asyncChecks.trim() ? ['async'] : []),
                ...(dbChecks.trim() ? ['db_migration'] : []),
                ...(authzChecks.trim() ? ['authz'] : []),
                ...(loadChecks.trim() ? ['load'] : []),
                ...(dastChecks.trim() ? ['dast'] : []),
                ...(iac ? ['iac'] : []),
              ];
              return techniques.length
                ? {
                    techniques,
                    ...(mutation
                      ? {
                          mutation_paths: mutationPaths
                            .split(',')
                            .map((s) => s.trim())
                            .filter(Boolean),
                          mutation_max_mutants: mutationMaxMutants,
                        }
                      : {}),
                    ...(protocolChecks.trim()
                      ? {
                          protocol_checks: protocolChecks
                            .split(',')
                            .map((s) => s.trim())
                            .filter(Boolean),
                        }
                      : {}),
                    ...(asyncChecks.trim()
                      ? {
                          async_checks: asyncChecks
                            .split(',')
                            .map((s) => s.trim())
                            .filter(Boolean),
                        }
                      : {}),
                    ...Object.fromEntries(
                      (
                        [
                          ['db_checks', dbChecks],
                          ['authz_checks', authzChecks],
                          ['load_checks', loadChecks],
                          ['dast_checks', dastChecks],
                        ] as const
                      )
                        .filter(([, v]) => v.trim())
                        .map(([k, v]) => [
                          k,
                          v.split(',').map((s) => s.trim()).filter(Boolean),
                        ]),
                    ),
                    ...(iac ? { iac: true } : {}),
                  }
                : {};
            })(),
            ...(requiresMocks.trim()
              ? {
                  requires_mocks: requiresMocks
                    .split(',')
                    .map((s) => s.trim())
                    .filter(Boolean),
                  mock_expect: mockExpect
                    .split(';')
                    .map((s) => s.trim())
                    .filter(Boolean),
                  mock_runtime: mockRuntime,
                }
              : {}),
          }),
        },
      );
      setPlanName('');
      await loadPlans();
      if (created.plan_revision) {
        await inspectRevision(created.plan_revision);
      }
    } catch (err) {
      setError(err);
    } finally {
      setCreating(false);
    }
  };

  const onApprove = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedPlan || !confirmHash) return;
    setApproving(true);
    setModalError(null);
    try {
      await apiRequest(
        `/api/v1/projects/${encodeURIComponent(projectId)}/plans/${selectedPlan.plan_revision}/approvals`,
        {
          method: 'POST',
          body: JSON.stringify({
            content_hash: selectedPlan.content_hash,
            confirm_all: true,
          }),
        },
      );
      setApproveOpen(false);
      setConfirmHash(false);
      await loadPlans();
    } catch (err) {
      setModalError(err);
    } finally {
      setApproving(false);
    }
  };

  const onLaunchRun = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedPlan) return;
    setModalError(null);
    try {
      const resp = await apiRequest<{ run_id: string }>(
        `/api/v1/projects/${encodeURIComponent(projectId)}/runs`,
        {
          method: 'POST',
          body: JSON.stringify({
            plan_selector: String(selectedPlan.plan_revision),
            max_workers: maxWorkers,
            fail_fast: failFast,
            run_name: runName.trim() || undefined,
          }),
        },
      );
      setLaunchOpen(false);
      navigate(`/runs/${encodeURIComponent(resp.run_id)}`);
    } catch (err) {
      setModalError(err);
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Plans &amp; Approvals</h1>
          <p className="page-subtitle mono">Project: {projectId}</p>
        </div>
      </div>

      <ErrorBanner error={error} />

      <div className="card">
        <h2>Generate plan</h2>
        <form onSubmit={(e) => void onCreatePlan(e)} className="row-actions" style={{ alignItems: 'flex-end' }}>
          <div className="field" style={{ marginBottom: 0 }}>
            <label htmlFor="plan-scope">Scope types (comma-separated)</label>
            <input
              id="plan-scope"
              type="text"
              value={scopeInput}
              onChange={(e) => setScopeInput(e.target.value)}
            />
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label htmlFor="plan-name">Plan name (optional)</label>
            <input
              id="plan-name"
              type="text"
              value={planName}
              onChange={(e) => setPlanName(e.target.value)}
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={creating}>
            {creating ? 'Generating…' : 'Create plan'}
          </button>
          <div className="field" style={{ marginBottom: 0 }}>
            <label>
              <input
                type="checkbox"
                checked={mutation}
                onChange={(e) => setMutation(e.target.checked)}
              />{' '}
              Mutation testing (unit/integration, opt-in)
            </label>
            {mutation ? (
              <>
                <label htmlFor="mutation-paths">
                  Mutation paths (comma-separated, optional)
                </label>
                <input
                  id="mutation-paths"
                  type="text"
                  value={mutationPaths}
                  onChange={(e) => setMutationPaths(e.target.value)}
                  placeholder="backend/app.py"
                />
                <label htmlFor="mutation-max">Max mutants</label>
                <input
                  id="mutation-max"
                  type="number"
                  value={mutationMaxMutants}
                  onChange={(e) => setMutationMaxMutants(Number(e.target.value))}
                />
              </>
            ) : null}
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label htmlFor="protocol-checks">
              Protocol spec files (JSON/YAML in project, comma-separated;
              technique protocol, api/integration/system)
            </label>
            <input
              id="protocol-checks"
              type="text"
              value={protocolChecks}
              onChange={(e) => setProtocolChecks(e.target.value)}
              placeholder="specs/protocol.json"
            />
            <label htmlFor="async-checks">
              Async spec files (JSON/YAML in project, comma-separated;
              technique async, integration/system)
            </label>
            <input
              id="async-checks"
              type="text"
              value={asyncChecks}
              onChange={(e) => setAsyncChecks(e.target.value)}
              placeholder="specs/async.json"
            />
            {(
              [
                ['db-checks', 'DB spec files (sandbox postgres)', dbChecks, setDbChecks, 'specs/db.json'],
                ['authz-checks', 'AuthZ spec files (persona matrix)', authzChecks, setAuthzChecks, 'specs/authz.json'],
                ['load-checks', 'Load spec files (HIGH RISK, bounded, sandbox only)', loadChecks, setLoadChecks, 'specs/load.json'],
                ['dast-checks', 'DAST spec files (passive / gated ZAP)', dastChecks, setDastChecks, 'specs/dast.json'],
              ] as const
            ).map(([id, label, value, setter, placeholder]) => (
              <span key={id}>
                <label htmlFor={id}>{label}</label>
                <input id={id} type="text" value={value}
                  onChange={(e) => setter(e.target.value)} placeholder={placeholder} />
              </span>
            ))}
            <label htmlFor="iac-enabled">
              <input id="iac-enabled" type="checkbox" checked={iac}
                onChange={(e) => setIac(e.target.checked)} /> IaC config checks
            </label>
          </div>
          <div className="field" style={{ marginBottom: 0 }}>
            <label htmlFor="requires-mocks">
              Requires mocks (approved services, comma-separated)
            </label>
            <input
              id="requires-mocks"
              type="text"
              value={requiresMocks}
              onChange={(e) => setRequiresMocks(e.target.value)}
              placeholder="default"
            />
            <label htmlFor="mock-expect">
              Expected mock calls (; separated, e.g. GET /health)
            </label>
            <input
              id="mock-expect"
              type="text"
              value={mockExpect}
              onChange={(e) => setMockExpect(e.target.value)}
            />
            <label htmlFor="mock-runtime">Mock runtime</label>
            <select
              id="mock-runtime"
              value={mockRuntime}
              onChange={(e) => setMockRuntime(e.target.value)}
            >
              <option value="builtin">Built-in stub server</option>
              <option value="wiremock">
                WireMock (opt-in, pre-pull required)
              </option>
            </select>
          </div>
        </form>
      </div>

      <div className="card">
        <h2>Revisions</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Rev</th>
                <th>Name</th>
                <th>Scope</th>
                <th>Hash</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {plans.map((p) => (
                <tr key={p.plan_revision}>
                  <td>{p.plan_revision}</td>
                  <td>{p.plan_name || '—'}</td>
                  <td>{p.scope_types.join(', ')}</td>
                  <td className="mono">{p.content_hash.slice(0, 12)}…</td>
                  <td>
                    <StatusBadge
                      status={p.approval_status || (p.approved ? 'approved' : 'pending')}
                    />
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void inspectRevision(p.plan_revision)}
                    >
                      Review
                    </button>
                  </td>
                </tr>
              ))}
              {plans.length === 0 && (
                <tr>
                  <td colSpan={6}>No plans generated yet.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {selectedPlan && (
        <div className="card">
          <div className="page-header" style={{ marginBottom: 12 }}>
            <div>
              <h2 style={{ margin: 0 }}>
                Plan Revision {selectedPlan.plan_revision}{' '}
                {selectedPlan.plan_name ? `(${selectedPlan.plan_name})` : ''}
              </h2>
              <div className="mono" style={{ fontSize: '0.8rem', color: 'var(--ink-muted)' }}>
                Hash: {selectedPlan.content_hash}
              </div>
            </div>
            <div className="row-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  setConfirmHash(false);
                  setModalError(null);
                  setApproveOpen(true);
                }}
              >
                Approve plan
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setModalError(null);
                  setLaunchOpen(true);
                }}
              >
                Launch run
              </button>
            </div>
          </div>

          <h3>Included checks ({selectedPlan.included_checks.length})</h3>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Check</th>
                  <th>Capability</th>
                  <th>Risk</th>
                  <th>Oracle source</th>
                  <th>Command</th>
                </tr>
              </thead>
              <tbody>
                {selectedPlan.included_checks.map((c) => (
                  <tr key={c.key}>
                    <td className="mono">{c.key}</td>
                    <td className="mono">{c.capability_id}</td>
                    <td>{c.risk_level || '—'}</td>
                    <td>
                      <SourceBadge source={c.expectation_source || c.execution_spec?.expectation_source} />
                    </td>
                    <td className="mono">
                      {Array.isArray(c.command)
                        ? c.command.join(' ')
                        : c.command ||
                          (Array.isArray(c.execution_spec?.command_argv)
                            ? c.execution_spec.command_argv.join(' ')
                            : '—')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <Modal title="Approve plan binding" open={approveOpen} onClose={() => setApproveOpen(false)}>
        <ErrorBanner error={modalError} />
        <form onSubmit={(e) => void onApprove(e)}>
          <p>
            Approve revision <strong>{selectedPlan?.plan_revision}</strong> with exact hash:
          </p>
          <p className="mono" style={{ wordBreak: 'break-all' }}>
            {selectedPlan?.content_hash}
          </p>
          <div className="checkbox-row">
            <input
              id="confirm-approval-hash"
              type="checkbox"
              checked={confirmHash}
              onChange={(e) => setConfirmHash(e.target.checked)}
            />
            <label htmlFor="confirm-approval-hash">
              I reviewed the included checks, network policy, and content hash above.
            </label>
          </div>
          <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
            <button type="button" className="btn" onClick={() => setApproveOpen(false)}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={!confirmHash || approving}>
              {approving ? 'Approving…' : 'Confirm approval'}
            </button>
          </div>
        </form>
      </Modal>

      <Modal title="Launch run" open={launchOpen} onClose={() => setLaunchOpen(false)}>
        <ErrorBanner error={modalError} />
        <form onSubmit={(e) => void onLaunchRun(e)}>
          <div className="field">
            <label htmlFor="launch-run-name">Run name (optional)</label>
            <input
              id="launch-run-name"
              type="text"
              value={runName}
              onChange={(e) => setRunName(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="launch-max-workers">Max concurrent workers (1..16)</label>
            <input
              id="launch-max-workers"
              type="number"
              min={1}
              max={16}
              value={maxWorkers}
              onChange={(e) => setMaxWorkers(Number(e.target.value))}
            />
          </div>
          <div className="checkbox-row">
            <input
              id="launch-fail-fast"
              type="checkbox"
              checked={failFast}
              onChange={(e) => setFailFast(e.target.checked)}
            />
            <label htmlFor="launch-fail-fast">Fail fast (abort sibling checks on first failure)</label>
          </div>
          <div className="row-actions" style={{ justifyContent: 'flex-end' }}>
            <button type="button" className="btn" onClick={() => setLaunchOpen(false)}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary">
              Start run
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
