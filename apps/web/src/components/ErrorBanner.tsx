import { ApiClientError } from '../api/client';

export function ErrorBanner({ error }: { error: unknown }) {
  if (!error) return null;
  if (error instanceof ApiClientError) {
    return (
      <div className="error-banner" role="alert">
        <strong>{error.message}</strong>
        {error.details.filter((d) => d.message !== error.message).length > 0 && (
          <ul>
            {error.details
              .filter((d) => d.message !== error.message)
              .map((d, idx) => (
              <li key={`${d.field}-${idx}`}>
                <code>{d.field}</code>: {d.message}
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }
  return (
    <div className="error-banner" role="alert">
      <strong>{error instanceof Error ? error.message : String(error)}</strong>
    </div>
  );
}
