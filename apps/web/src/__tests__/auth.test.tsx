import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { AuthProvider } from '../context/AuthContext';
import { LoginPage } from '../pages/LoginPage';

describe('LoginPage', () => {
  afterEach(() => {
    window.sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it('exchanges bootstrap token and stores JWT pair in sessionStorage', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          access_token: 'acc.jwt.token',
          refresh_token: 'ref.jwt.token',
          token_type: 'bearer',
          expires_in: 86400,
          projects: ['*'],
          scopes: ['read', 'write'],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    vi.stubGlobal('fetch', fetchMock);

    render(
      <AuthProvider>
        <MemoryRouter initialEntries={['/login']}>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/projects" element={<div>Projects destination</div>} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>,
    );

    fireEvent.change(screen.getByLabelText(/bootstrap token/i), { target: { value: 'secret-token-123456' } });
    fireEvent.click(screen.getByRole('button', { name: /sign in/i }));

    await waitFor(() => expect(screen.getByText('Projects destination')).toBeInTheDocument());
    expect(window.sessionStorage.getItem('asta_access_token')).toBe('acc.jwt.token');
    expect(window.sessionStorage.getItem('asta_refresh_token')).toBe('ref.jwt.token');
  });
});
