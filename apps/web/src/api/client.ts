import type { ApiErrorDetail, ApiErrorEnvelope, AuthTokens } from './types';

export class ApiClientError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: ApiErrorDetail[];

  constructor(code: string, message: string, status: number, details: ApiErrorDetail[] = []) {
    super(message);
    this.name = 'ApiClientError';
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

const ACCESS_KEY = 'asta_access_token';
const REFRESH_KEY = 'asta_refresh_token';
let sessionEpoch = 0;

export function getStoredAccessToken(): string | null {
  return window.sessionStorage.getItem(ACCESS_KEY);
}

export function getStoredRefreshToken(): string | null {
  return window.sessionStorage.getItem(REFRESH_KEY);
}

export function setStoredTokens(tokens: Pick<AuthTokens, 'access_token' | 'refresh_token'>): void {
  window.sessionStorage.setItem(ACCESS_KEY, tokens.access_token);
  window.sessionStorage.setItem(REFRESH_KEY, tokens.refresh_token);
}

export function clearStoredTokens(): void {
  sessionEpoch += 1;
  window.sessionStorage.removeItem(ACCESS_KEY);
  window.sessionStorage.removeItem(REFRESH_KEY);
}

let refreshPromise: Promise<string | null> | null = null;

export async function tryRefreshAccessToken(): Promise<string | null> {
  const refreshToken = getStoredRefreshToken();
  if (!refreshToken) return null;
  if (refreshPromise) return refreshPromise;
  const epochAtStart = sessionEpoch;
  refreshPromise = (async () => {
    try {
      const resp = await fetch('/api/v1/auth/refresh', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });
      if (!resp.ok) {
        clearStoredTokens();
        window.dispatchEvent(new CustomEvent('asta:auth-expired'));
        return null;
      }
      const data = (await resp.json()) as AuthTokens;
      if (sessionEpoch !== epochAtStart) {
        return null;
      }
      setStoredTokens(data);
      return data.access_token;
    } catch {
      return null;
    } finally {
      refreshPromise = null;
    }
  })();
  return refreshPromise;
}

async function parseErrorResponse(resp: Response): Promise<ApiClientError> {
  try {
    const body = (await resp.json()) as Partial<ApiErrorEnvelope>;
    if (body && body.error) {
      return new ApiClientError(
        body.error.code || `http_${resp.status}`,
        body.error.message || resp.statusText,
        resp.status,
        Array.isArray(body.error.details) ? body.error.details : [],
      );
    }
  } catch {
    // Non-JSON error body fallback.
  }
  return new ApiClientError(`http_${resp.status}`, resp.statusText || 'Request failed', resp.status);
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit & { auth?: boolean } = {},
): Promise<T> {
  const { auth = true, headers, ...rest } = options;
  const makeHeaders = (token: string | null): Headers => {
    const h = new Headers(headers);
    if (rest.body && !h.has('Content-Type')) {
      h.set('Content-Type', 'application/json');
    }
    if (auth && token) {
      h.set('Authorization', `Bearer ${token}`);
    }
    return h;
  };

  let token = auth ? getStoredAccessToken() : null;
  let resp = await fetch(path, { ...rest, headers: makeHeaders(token) });
  if (resp.status === 401 && auth && getStoredRefreshToken()) {
    token = await tryRefreshAccessToken();
    if (token) {
      resp = await fetch(path, { ...rest, headers: makeHeaders(token) });
    }
  }
  if (!resp.ok) {
    throw await parseErrorResponse(resp);
  }
  return (await resp.json()) as T;
}

export async function apiFetchBlob(path: string): Promise<Blob> {
  let token = getStoredAccessToken();
  let resp = await fetch(path, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  if (resp.status === 401 && getStoredRefreshToken()) {
    token = await tryRefreshAccessToken();
    if (token) {
      resp = await fetch(path, {
        headers: { Authorization: `Bearer ${token}` },
      });
    }
  }
  if (!resp.ok) {
    throw await parseErrorResponse(resp);
  }
  return await resp.blob();
}
