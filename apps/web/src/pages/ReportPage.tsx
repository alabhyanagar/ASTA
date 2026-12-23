import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';

import { apiFetchBlob, apiRequest } from '../api/client';
import type { ArtifactMeta, BugCard } from '../api/types';
import { ErrorBanner } from '../components/ErrorBanner';
import { MediaViewer } from '../components/MediaViewer';
import { SourceBadge } from '../components/SourceBadge';
import { StatusBadge } from '../components/StatusBadge';

interface ReportFormatRow {
  format: string;
  filename: string;
  exists: boolean;
  size_bytes: number | null;
}

interface BugCardsPayload {
  run_id: string;
  verdict?: string;
  bug_cards: BugCard[];
  ai_diagnosis?: {
    executive_summary?: string;
    model?: string;
    likely_root_causes?: string[];
    cited_evidence_ids?: string[];
  } | null;
}

export function ReportPage() {
  const { runId = '' } = useParams();
  const [tab, setTab] = useState<'bugs' | 'artifacts' | 'exports'>('bugs');
  const [bugData, setBugData] = useState<BugCardsPayload | null>(null);
  const [artifacts, setArtifacts] = useState<ArtifactMeta[]>([]);
  const [formats, setFormats] = useState<ReportFormatRow[]>([]);
  const [selectedArtifact, setSelectedArtifact] = useState<ArtifactMeta | null>(null);
  const [error, setError] = useState<unknown>(null);

  const loadAll = async () => {
    setError(null);
    try {
      const [bugs, arts, reps] = await Promise.all([
        apiRequest<BugCardsPayload>(`/api/v1/runs/${encodeURIComponent(runId)}/bug-cards`),
        apiRequest<{ artifacts: ArtifactMeta[] }>(`/api/v1/runs/${encodeURIComponent(runId)}/artifacts`),
        apiRequest<{ formats: ReportFormatRow[] }>(`/api/v1/runs/${encodeURIComponent(runId)}/reports`),
      ]);
      setBugData(bugs);
      setArtifacts(arts.artifacts);
      setFormats(reps.formats);
      if (!selectedArtifact) {
        const firstMedia = arts.artifacts.find((a) =>
          ['trace', 'video', 'screenshot'].includes(a.artifact_type),
        );
        if (firstMedia) setSelectedArtifact(firstMedia);
      }
    } catch (err) {
      setError(err);
    }
  };

  useEffect(() => {
    setBugData(null);
    setArtifacts([]);
    setFormats([]);
    setSelectedArtifact(null);
    setError(null);
    void loadAll();
  }, [runId]);

  const generateFormat = async (format: string) => {
    setError(null);
    try {
      await apiRequest(`/api/v1/runs/${encodeURIComponent(runId)}/reports`, {
        method: 'POST',
        body: JSON.stringify({ format, no_ai: true }),
      });
      await loadAll();
    } catch (err) {
      setError(err);
    }
  };

  const downloadFormat = async (row: ReportFormatRow) => {
    setError(null);
    try {
      const blob = await apiFetchBlob(`/api/v1/runs/${encodeURIComponent(runId)}/reports/${row.format}`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = row.filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err);
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Report — {runId}</h1>
          <p className="page-subtitle">
            Verdict: <StatusBadge status={bugData?.verdict || 'unknown'} />
          </p>
        </div>
      </div>

      <ErrorBanner error={error} />

      {bugData?.ai_diagnosis && (
        <div className="warn-banner">
          <div className="row-actions" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
            <strong>AI Failure Diagnosis (Non-Authoritative)</strong>
            <SourceBadge source="ai_inferred" />
          </div>
          <p style={{ margin: 0 }}>{bugData.ai_diagnosis.executive_summary}</p>
        </div>
      )}

      <div className="tabs" role="tablist" aria-label="Report sections">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'bugs'}
          className="tab-btn"
          onClick={() => setTab('bugs')}
        >
          Bug cards ({bugData?.bug_cards.length ?? 0})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'artifacts'}
          className="tab-btn"
          onClick={() => setTab('artifacts')}
        >
          Artifacts &amp; Trace ({artifacts.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'exports'}
          className="tab-btn"
          onClick={() => setTab('exports')}
        >
          Exports
        </button>
      </div>

      {tab === 'bugs' && (
        <div>
          {(bugData?.bug_cards || []).map((card) => (
            <article key={card.bug_id} className="card">
              <div className="row-actions" style={{ justifyContent: 'space-between' }}>
                <h2 style={{ margin: 0, fontSize: '1.1rem' }}>
                  [{card.severity.toUpperCase()}] {card.title}
                </h2>
                <SourceBadge source="deterministic" />
              </div>
              <p className="mono" style={{ fontSize: '0.82rem', color: 'var(--ink-muted)' }}>
                {card.bug_id} • {card.category} • Affected checks: {(card.affected_checks || []).length}
              </p>
              {card.evidence_refs && card.evidence_refs.length > 0 && (
                <p>
                  <strong>Evidence:</strong>{' '}
                  {card.evidence_refs.map((r, i) => (
                    <code key={i} style={{ marginRight: 8 }}>
                      {r.artifact_id}
                    </code>
                  ))}
                </p>
              )}
              {card.ai_explanation && (
                <div className="warn-banner" style={{ marginBottom: 0 }}>
                  <SourceBadge source="ai_inferred" />{' '}
                  <span>{card.ai_explanation.summary}</span>
                </div>
              )}
            </article>
          ))}
          {(bugData?.bug_cards || []).length === 0 && (
            <div className="card">No bug cards recorded for this run.</div>
          )}
        </div>
      )}

      {tab === 'artifacts' && (
        <div className="card">
          <div className="table-wrap" style={{ marginBottom: 16 }}>
            <table>
              <thead>
                <tr>
                  <th>Artifact ID</th>
                  <th>Type</th>
                  <th>Size</th>
                  <th>Redaction</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {artifacts.map((art) => (
                  <tr key={art.artifact_id}>
                    <td className="mono">{art.artifact_id}</td>
                    <td>{art.artifact_type}</td>
                    <td>{art.size_bytes ?? '—'} B</td>
                    <td>{art.redaction_state || '—'}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setSelectedArtifact(art)}
                      >
                        Inspect
                      </button>
                    </td>
                  </tr>
                ))}
                {artifacts.length === 0 && (
                  <tr>
                    <td colSpan={5}>No artifacts stored for this run.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          {selectedArtifact && <MediaViewer artifact={selectedArtifact} />}
        </div>
      )}

      {tab === 'exports' && (
        <div className="card">
          <div className="row-actions" style={{ marginBottom: 12 }}>
            <button type="button" className="btn btn-primary" onClick={() => void generateFormat('all')}>
              Generate all formats
            </button>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Format</th>
                  <th>Filename</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {formats.map((row) => (
                  <tr key={row.format}>
                    <td>{row.format}</td>
                    <td className="mono">{row.filename}</td>
                    <td>
                      <StatusBadge status={row.exists ? 'completed' : 'pending'} />
                    </td>
                    <td>
                      <div className="row-actions">
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => void generateFormat(row.format)}
                        >
                          Generate
                        </button>
                        {row.exists && (
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => void downloadFormat(row)}
                          >
                            Download
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
