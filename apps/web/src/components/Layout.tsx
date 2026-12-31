import { useEffect, useState } from 'react';
import { NavLink, Outlet } from 'react-router-dom';

import { apiRequest } from '../api/client';
import type { HealthInfo } from '../api/types';
import { useAuth } from '../context/AuthContext';

export function Layout() {
  const { user, logout } = useAuth();
  const [health, setHealth] = useState<HealthInfo | null>(null);

  useEffect(() => {
    let active = true;
    const load = () => {
      apiRequest<HealthInfo>('/api/v1/health', { auth: false })
        .then((info) => {
          if (active) setHealth(info);
        })
        .catch(() => {
          if (active) setHealth(null);
        });
    };
    load();
    const timer = window.setInterval(load, 10000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  return (
    <div className="app-shell">
      <a href="#main-content" className="skip-link">
        Skip to main content
      </a>
      <aside className="sidebar">
        <div className="brand">
          ASTA{health?.version ? <span> v{health.version}</span> : null}
        </div>
        <nav aria-label="Primary navigation">
          <ul className="nav-list">
            <li>
              <NavLink to="/projects" className="nav-link">
                Projects
              </NavLink>
            </li>
            <li>
              <NavLink to="/runs" className="nav-link">
                Runs
              </NavLink>
            </li>
            <li>
              <NavLink to="/diff" className="nav-link">
                Diff
              </NavLink>
            </li>
            <li>
              <NavLink to="/usecases" className="nav-link">
                Use Cases
              </NavLink>
            </li>
            <li>
              <NavLink to="/cases" className="nav-link">
                Test Cases
              </NavLink>
            </li>
            <li>
              <NavLink to="/codegen" className="nav-link">
                Generated Tests
              </NavLink>
            </li>
            <li>
              <NavLink to="/defects" className="nav-link">
                Defects
              </NavLink>
            </li>
            <li>
              <NavLink to="/mocks" className="nav-link">
                Mocks
              </NavLink>
            </li>
          </ul>
        </nav>
        <div className="sidebar-footer">
          <div>
            Signed in: <strong>{user?.subject}</strong>
          </div>
          <div className="mono">
            Scopes: {user?.scopes.join(', ')}
          </div>
          <button type="button" className="btn btn-sm" onClick={() => void logout()}>
            Sign out
          </button>
        </div>
      </aside>
      <div className="content-area">
        <header className="topbar">
          <div>
            {health?.active_run ? (
              <span className="badge badge-info">Worker busy (run active)</span>
            ) : (
              <span className="badge badge-ok">Worker idle</span>
            )}
          </div>
          <div className="mono" style={{ fontSize: '0.8rem', color: 'var(--ink-muted)' }}>
            Projects: {user?.projects.join(', ')}
          </div>
        </header>
        <main id="main-content" className="main-panel" tabIndex={-1}>
          <Outlet />
        </main>
      </div>
    </div>
  );
}
