import React from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';

import { Layout } from './components/Layout';
import { AuthProvider, useAuth } from './context/AuthContext';
import { DefectsPage } from './pages/DefectsPage';
import { DiffPage } from './pages/DiffPage';
import { GeneratedTestsPage } from './pages/GeneratedTestsPage';
import { LoginPage } from './pages/LoginPage';
import { MocksPage } from './pages/MocksPage';
import { PlansPage } from './pages/PlansPage';
import { ProjectDetailPage } from './pages/ProjectDetailPage';
import { ProjectsPage } from './pages/ProjectsPage';
import { ReportPage } from './pages/ReportPage';
import { RunDetailPage } from './pages/RunDetailPage';
import { RunsPage } from './pages/RunsPage';
import { TestCasesPage } from './pages/TestCasesPage';
import { UseCasesPage } from './pages/UseCasesPage';

function RequireAuth({ children }: { children: React.ReactElement }) {
  const { user, loading } = useAuth();
  if (loading) return <p style={{ padding: 24 }}>Checking session…</p>;
  if (!user) return <Navigate to="/login" replace />;
  return children;
}

export function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route
            element={
              <RequireAuth>
                <Layout />
              </RequireAuth>
            }
          >
            <Route path="/" element={<Navigate to="/projects" replace />} />
            <Route path="/projects" element={<ProjectsPage />} />
            <Route path="/projects/:projectId" element={<ProjectDetailPage />} />
            <Route path="/projects/:projectId/plans" element={<PlansPage />} />
            <Route path="/runs" element={<RunsPage />} />
            <Route path="/runs/:runId" element={<RunDetailPage />} />
            <Route path="/runs/:runId/report" element={<ReportPage />} />
            <Route path="/diff" element={<DiffPage />} />
            <Route path="/usecases" element={<UseCasesPage />} />
            <Route path="/cases" element={<TestCasesPage />} />
            <Route path="/codegen" element={<GeneratedTestsPage />} />
            <Route path="/defects" element={<DefectsPage />} />
            <Route path="/mocks" element={<MocksPage />} />
          </Route>
          <Route
            path="*"
            element={
              <div style={{ padding: 24 }}>
                <h1>Page not found</h1>
                <p>The page you requested does not exist.</p>
                <a href="/projects">Go to projects</a>
              </div>
            }
          />
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  );
}
