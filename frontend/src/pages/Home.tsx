import { useState, type FormEvent } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { api, errorMessage } from "../api";
import { lastOrg, useMe, useSession } from "../session";
import { NoOrganizationPage } from "../features/access/NoOrganization";
import { LogoMark } from "../components/Logo";
import { Spinner } from "../components/ui";
import { Icon } from "../components/Icon";
import { slugify } from "../lib/format";
import { useDocumentTitle } from "../lib/hooks";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";

export function HomePage() {
  const me = useMe();
  const [params] = useSearchParams();
  const orgs = me.organizations;
  // A platform manager administers without being in any organization: the administration panel is home.
  const role = me.user.platformRole;
  if (role === "manager" && orgs.length === 0) return <Navigate to="/admin" replace />;
  if (orgs.length === 0 && role === "admin" && params.get("create") !== "1") return <Navigate to="/admin" replace />;
  if (orgs.length > 0 && params.get("create") !== "1") {
    const remembered = lastOrg();
    const target = orgs.find((o) => o.slug === remembered) ?? orgs[0];
    return <Navigate to={`/${target.slug}`} replace />;
  }
  return <CreateOrgPage />;
}

function CreateOrgPage() {
  const me = useMe();
  const { config } = useSession();
  // Organizations are created by Pattern admins (or by anyone on a development instance).
  if (me.user.platformRole !== "admin" && !config?.openOrgCreation) return <NoOrganizationPage />;
  return <CreateOrgForm />;
}

function CreateOrgForm() {
  useDocumentTitle("Crear organización");
  const me = useMe();
  const { refresh, logout } = useSession();
  const platformAdmin = me.user.platformRole === "admin";
  const [ownerEmail, setOwnerEmail] = useState("");
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const first = me.organizations.length === 0;
  const slug = slugify(name);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const org = await api.createOrg(name.trim(), platformAdmin ? ownerEmail.trim() : undefined);
      await refresh();
      navigate(`/${org.slug}/projects/new`, { replace: true });
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  const firstName = (me.user.name || "").split(" ")[0];

  return (
    <div className="onboard">
      <div className="onboard-card">
        <LogoMark size={48} />
        <h1 className="onboard-title">{first ? `Hola${firstName ? `, ${firstName}` : ""}. Crea tu organización` : "Nueva organización"}</h1>
        <p className="muted">
          {first
            ? "Una organización agrupa los proyectos y a las personas que los vigilan. Si tu equipo ya usa Warden, pide que te inviten con tu correo y vuelve a entrar."
            : "Cada organización tiene sus propios proyectos, miembros y alertas."}
        </p>
        <form onSubmit={onSubmit} className="onboard-form">
          <div className="field">
            <label className="field-label" htmlFor="org-name">
              Nombre de la organización
            </label>
            <Input
              id="org-name"
              className="h-11 text-base"
              placeholder="Pattern"
              value={name}
              onChange={(e) => setName(e.target.value)}
              autoFocus
              required
              maxLength={80}
            />
            <p className="field-hint">
              Dirección: <code>/{slug || "tu-organizacion"}</code>
            </p>
          </div>
          {platformAdmin && (
            <div className="field">
              <label className="field-label" htmlFor="org-owner">
                Correo del propietario <span className="muted">(opcional)</span>
              </label>
              <Input
                id="org-owner"
                type="email"
                placeholder="responsable@cliente.com"
                value={ownerEmail}
                onChange={(e) => setOwnerEmail(e.target.value)}
              />
              <p className="field-hint">La persona del cliente que administrará la organización. Pattern mantiene acceso de supervisión.</p>
            </div>
          )}
          {error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
          <Button type="submit" size="lg" className="w-full" disabled={busy || !name.trim()}>
            {busy && <Spinner size={14} />} Crear organización
          </Button>
        </form>
        <div className="onboard-foot">
          {first ? (
            <>
              <span className="muted small">Conectado como {me.user.email}</span>
              <button
                type="button"
                className="link-btn small"
                onClick={async () => {
                  await logout();
                  navigate("/login", { replace: true });
                }}
              >
                Cerrar sesión
              </button>
            </>
          ) : (
            <Link to="/" className="link small">
              <Icon name="chevronLeft" size={14} /> Volver
            </Link>
          )}
        </div>
      </div>
    </div>
  );
}
