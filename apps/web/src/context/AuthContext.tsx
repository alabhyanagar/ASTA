import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';

import {
  apiRequest,
  clearStoredTokens,
  getStoredAccessToken,
  getStoredRefreshToken,
  setStoredTokens,
} from '../api/client';
import type { AuthMe, AuthTokens } from '../api/types';

interface AuthContextValue {
  user: AuthMe | null;
  loading: boolean;
  login: (bootstrapToken: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthMe | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const onExpired = () => {
      setUser(null);
    };
    window.addEventListener('asta:auth-expired', onExpired);
    const token = getStoredAccessToken();
    if (!token) {
      setLoading(false);
      return () => window.removeEventListener('asta:auth-expired', onExpired);
    }
    apiRequest<AuthMe>('/api/v1/auth/me')
      .then(setUser)
      .catch(() => {
        clearStoredTokens();
        setUser(null);
      })
      .finally(() => setLoading(false));
    return () => window.removeEventListener('asta:auth-expired', onExpired);
  }, []);

  const login = useCallback(async (bootstrapToken: string) => {
    const tokens = await apiRequest<AuthTokens>('/api/v1/auth/token', {
      method: 'POST',
      auth: false,
      body: JSON.stringify({ bootstrap_token: bootstrapToken }),
    });
    setStoredTokens(tokens);
    setUser({
      subject: 'local-operator',
      projects: tokens.projects,
      scopes: tokens.scopes,
    });
  }, []);

  const logout = useCallback(async () => {
    const refresh = getStoredRefreshToken();
    if (refresh) {
      try {
        await apiRequest('/api/v1/auth/logout', {
          method: 'POST',
          auth: false,
          body: JSON.stringify({ refresh_token: refresh }),
        });
      } catch {
        // Always clear local session even if token already expired.
      }
    }
    clearStoredTokens();
    setUser(null);
  }, []);

  return (
    <AuthContext.Provider value={{ user, loading, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider');
  }
  return ctx;
}
