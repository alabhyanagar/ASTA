import { FormEvent, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { ErrorBanner } from '../components/ErrorBanner';
import { useAuth } from '../context/AuthContext';

export function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const [token, setToken] = useState('');
  const [error, setError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await login(token.trim());
      navigate('/projects', { replace: true });
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="login-page">
      <div className="login-card">
        <h1 style={{ marginTop: 0, fontSize: '1.5rem' }}>Sign in to ASTA</h1>
        <p className="page-subtitle" style={{ marginBottom: 18 }}>
          Enter the local bootstrap token from <code>.asta/api_bootstrap_token</code> (or{' '}
          <code>ASTA_API_BOOTSTRAP_TOKEN</code>).
        </p>
        <ErrorBanner error={error} />
        <form onSubmit={(e) => void onSubmit(e)}>
          <div className="field">
            <label htmlFor="bootstrap-token">Bootstrap token</label>
            <input
              id="bootstrap-token"
              type="password"
              autoComplete="current-password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              required
            />
          </div>
          <button type="submit" className="btn btn-primary" disabled={submitting} style={{ width: '100%', justifyContent: 'center' }}>
            {submitting ? 'Signing in…' : 'Sign in'}
          </button>
        </form>
      </div>
    </main>
  );
}
