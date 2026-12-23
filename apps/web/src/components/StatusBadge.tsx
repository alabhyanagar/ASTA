export function StatusBadge({ status }: { status?: string | null }) {
  const value = (status || 'unknown').toLowerCase();
  let cls = 'badge-neutral';
  if (['passed', 'completed', 'active', 'ok', 'accepted', 'approved'].includes(value)) {
    cls = 'badge-ok';
  } else if (['failed', 'error', 'rejected', 'failures found'].includes(value)) {
    cls = 'badge-fail';
  } else if (['flaky', 'partial', 'blocked', 'needs review', 'unreliable results'].includes(value)) {
    cls = 'badge-warn';
  } else if (['running', 'initializing', 'queued'].includes(value)) {
    cls = 'badge-info';
  }
  return <span className={`badge ${cls}`}>{status || 'unknown'}</span>;
}
