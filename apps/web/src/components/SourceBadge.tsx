export function SourceBadge({ source }: { source?: string | null }) {
  const raw = source || 'not recorded';
  const normalized = raw.toLowerCase();
  if (normalized.includes('ai')) {
    return <span className="badge badge-warn">AI-inferred (advisory)</span>;
  }
  if (normalized.includes('user')) {
    return <span className="badge badge-info">User criteria</span>;
  }
  if (
    normalized.includes('existing') ||
    normalized.includes('formal') ||
    normalized.includes('deterministic') ||
    normalized.includes('universal') ||
    normalized.includes('configured')
  ) {
    return <span className="badge badge-ok">Deterministic: {raw}</span>;
  }
  return <span className="badge badge-neutral">{raw}</span>;
}
