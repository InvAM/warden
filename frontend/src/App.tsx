import { Route, RouterProvider, createBrowserRouter, createRoutesFromElements } from "react-router-dom";
import { SessionProvider } from "./session";
import { ThemeProvider } from "./lib/theme";
import { ConfirmProvider, ToastProvider } from "./components/feedback";
import { NotFoundPanel, OrgLayout, OrgNotFound, ProjectLayout, RequireAuth, ToIssueList } from "./layout/guards";
import { LoginPage } from "./pages/Login";
import { MagicLinkVerifyPage } from "./features/access/platform";
import { AdminPanelPage } from "./features/access/AdminPanel";
import { HomePage } from "./pages/Home";
import { OrgProjectsPage } from "./pages/OrgProjects";
import { OrgSettingsPage } from "./pages/OrgSettings";
import { NewProjectPage } from "./pages/NewProject";
import { IssuesPage } from "./pages/Issues";
import { IssueDetailPage } from "./pages/IssueDetail";
import { ProjectSettingsPage } from "./pages/ProjectSettings";
import { orgRoutes, projectRoutes } from "./features";

// S4: a data router (rather than <BrowserRouter>) so forms can block navigation with useBlocker
// (components/forms.tsx → useUnsavedChanges).
const router = createBrowserRouter(
  createRoutesFromElements(
    <>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/login/enlace" element={<MagicLinkVerifyPage />} />
      <Route element={<RequireAuth />}>
        <Route index element={<HomePage />} />
        {/* Platform administration panel, outside the organization shell ("admin" is a reserved org slug). */}
        <Route path="admin" element={<AdminPanelPage />} />
        <Route path=":org" element={<OrgLayout />}>
          <Route index element={<OrgProjectsPage />} />
          <Route path="settings" element={<OrgSettingsPage />} />
          <Route path="projects/new" element={<NewProjectPage />} />
          {orgRoutes().map((r) => (
            <Route key={r.path} path={r.path} element={r.element} />
          ))}
          <Route path=":project" element={<ProjectLayout />}>
            <Route index element={<IssuesPage />} />
            {/* R4: `/:org/:project/issues` (no id) lands on the issue list instead of a 404. */}
            <Route path="issues" element={<ToIssueList />} />
            <Route path="issues/:id" element={<IssueDetailPage />} />
            <Route path="settings" element={<ProjectSettingsPage />} />
            {projectRoutes().map((r) => (
              <Route key={r.path} path={r.path} element={r.element} />
            ))}
          </Route>
          <Route path="*" element={<OrgNotFound />} />
        </Route>
      </Route>
      <Route
        path="*"
        element={
          <div className="center-page">
            <NotFoundPanel title="Página no encontrada" body="La dirección no corresponde a ninguna sección de Warden." />
          </div>
        }
      />
    </>,
  ),
);

export function App() {
  return (
    <ThemeProvider>
      <ToastProvider>
        <ConfirmProvider>
          <SessionProvider>
            <RouterProvider router={router} />
          </SessionProvider>
        </ConfirmProvider>
      </ToastProvider>
    </ThemeProvider>
  );
}
