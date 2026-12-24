import { useEffect, useId, useRef, useState } from 'react';

import { apiFetchBlob, apiRequest } from '../api/client';
import type { ArtifactMeta, TraceSummary } from '../api/types';
import { ErrorBanner } from './ErrorBanner';

const IMAGE_ARTIFACT_TYPES = new Set(['screenshot', 'visual_baseline', 'visual_diff']);

function imageAltText(artifact: ArtifactMeta): string {
  if (artifact.artifact_type === 'visual_baseline') {
    return `Visual baseline ${artifact.artifact_id}`;
  }
  if (artifact.artifact_type === 'visual_diff') {
    return `Visual diff ${artifact.artifact_id}`;
  }
  return `Playwright screenshot ${artifact.artifact_id}`;
}

export function MediaViewer({ artifact }: { artifact: ArtifactMeta }) {
  const searchInputId = useId();
  const ticketReqRef = useRef(0);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [ticketUrl, setTicketUrl] = useState<string | null>(null);
  const [trace, setTrace] = useState<TraceSummary | null>(null);
  const [traceQuery, setTraceQuery] = useState('');
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);

  const loadTicket = async () => {
    const reqId = ++ticketReqRef.current;
    setLoading(true);
    setError(null);
    try {
      const resp = await apiRequest<{ ticket: string; expires_in: number }>(
        `/api/v1/artifacts/${artifact.artifact_id}/ticket`,
        { method: 'POST' },
      );
      if (ticketReqRef.current !== reqId) return;
      setTicketUrl(`/api/v1/artifacts/${artifact.artifact_id}?ticket=${encodeURIComponent(resp.ticket)}`);
    } catch (err) {
      if (ticketReqRef.current !== reqId) return;
      setError(err);
    } finally {
      if (ticketReqRef.current === reqId) setLoading(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    let createdUrl: string | null = null;
    setError(null);
    setBlobUrl(null);
    setTicketUrl(null);
    setTrace(null);
    setTraceQuery('');

    if (IMAGE_ARTIFACT_TYPES.has(artifact.artifact_type)) {
      setLoading(true);
      apiFetchBlob(`/api/v1/artifacts/${artifact.artifact_id}`)
        .then((blob) => {
          if (cancelled) return;
          createdUrl = URL.createObjectURL(blob);
          setBlobUrl(createdUrl);
        })
        .catch((err) => {
          if (!cancelled) setError(err);
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    } else if (artifact.artifact_type === 'video') {
      void loadTicket();
    } else if (artifact.artifact_type === 'trace') {
      setLoading(true);
      apiRequest<TraceSummary>(`/api/v1/artifacts/${artifact.artifact_id}/trace`)
        .then((summary) => {
          if (!cancelled) setTrace(summary);
        })
        .catch((err) => {
          if (!cancelled) setError(err);
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    }

    return () => {
      cancelled = true;
      ticketReqRef.current += 1;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [artifact.artifact_id, artifact.artifact_type]);

  const downloadRaw = async () => {
    setError(null);
    try {
      const blob = await apiFetchBlob(`/api/v1/artifacts/${artifact.artifact_id}`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const ext =
        artifact.artifact_type === 'trace'
          ? 'zip'
          : IMAGE_ARTIFACT_TYPES.has(artifact.artifact_type)
            ? 'png'
            : artifact.artifact_type === 'video'
              ? 'webm'
              : artifact.artifact_type === 'layout_audit'
                ? 'json'
                : 'bin';
      a.download = `${artifact.artifact_id}.${ext}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setError(err);
    }
  };

  const filteredEvents = (trace?.events || []).filter((ev) => {
    if (!traceQuery.trim()) return true;
    const q = traceQuery.toLowerCase();
    return (
      ev.action.toLowerCase().includes(q) ||
      (ev.url || '').toLowerCase().includes(q) ||
      (ev.selector || '').toLowerCase().includes(q) ||
      (ev.error || '').toLowerCase().includes(q)
    );
  });

  return (
    <div className="media-preview">
      <div className="row-actions" style={{ justifyContent: 'space-between', marginBottom: 12 }}>
        <div>
          <strong>{artifact.artifact_type}</strong>{' '}
          <code className="mono">{artifact.artifact_id}</code>
        </div>
        <div className="row-actions">
          {artifact.artifact_type === 'video' && (
            <button type="button" className="btn btn-sm" onClick={() => void loadTicket()}>
              Refresh playback ticket
            </button>
          )}
          <button type="button" className="btn btn-sm" onClick={() => void downloadRaw()}>
            Download
          </button>
        </div>
      </div>

      <ErrorBanner error={error} />
      {loading && <p>Loading media evidence…</p>}

      {IMAGE_ARTIFACT_TYPES.has(artifact.artifact_type) && blobUrl && (
        <figure style={{ margin: 0 }}>
          <img src={blobUrl} alt={imageAltText(artifact)} />
        </figure>
      )}

      {artifact.artifact_type === 'video' && ticketUrl && (
        <video
          controls
          preload="metadata"
          src={ticketUrl}
          aria-label={`Playwright video ${artifact.artifact_id}`}
          onError={() => {
            void loadTicket();
          }}
        />
      )}

      {artifact.artifact_type === 'trace' && trace && (
        <div>
          <p style={{ marginTop: 0 }}>
            Events: <strong>{trace.event_count}</strong> | Duration:{' '}
            <strong>{trace.total_duration_ms.toFixed(1)} ms</strong>
            {trace.truncated ? ' (truncated)' : ''}
          </p>
          <div className="field">
            <label htmlFor={searchInputId}>Filter trace actions</label>
            <input
              id={searchInputId}
              type="text"
              value={traceQuery}
              onChange={(e) => setTraceQuery(e.target.value)}
              placeholder="Search action, URL, selector, or error..."
            />
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Action</th>
                  <th>Target / URL</th>
                  <th>Duration (ms)</th>
                  <th>Error</th>
                </tr>
              </thead>
              <tbody>
                {filteredEvents.map((ev) => (
                  <tr key={ev.call_id}>
                    <td className="mono">{ev.action}</td>
                    <td className="mono">{ev.url || ev.selector || '—'}</td>
                    <td>{ev.duration_ms != null ? ev.duration_ms.toFixed(1) : '—'}</td>
                    <td style={{ color: ev.error ? 'var(--fail-ink)' : undefined }}>
                      {ev.error || ''}
                    </td>
                  </tr>
                ))}
                {filteredEvents.length === 0 && (
                  <tr>
                    <td colSpan={4}>No matching trace events.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          {trace.console_errors.length > 0 && (
            <details style={{ marginTop: 12 }}>
              <summary>Console errors ({trace.console_errors.length})</summary>
              <ul>
                {trace.console_errors.map((msg, i) => (
                  <li key={i} className="mono">
                    {msg}
                  </li>
                ))}
              </ul>
            </details>
          )}
          {trace.network_errors.length > 0 && (
            <details style={{ marginTop: 12 }}>
              <summary>Network errors ({trace.network_errors.length})</summary>
              <ul>
                {trace.network_errors.map((ne, i) => (
                  <li key={i} className="mono">
                    {ne.method} {ne.status} {ne.url}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
