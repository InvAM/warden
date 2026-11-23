import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { Icon } from "../../components/Icon";
import { ssoLoginUrl } from "./api";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { rememberLogin } from "../../lib/lastLogin";

const SSO_ERRORS: Record<string, string> = {
  not_configured: "Esa organización no tiene SSO activo. Revisa el identificador o entra con Google.",
  invalid_response: "El proveedor de identidad devolvió una respuesta no válida. Intenta otra vez o avisa a un administrador.",
  domain_not_allowed: "Tu correo no pertenece a un dominio permitido en Warden.",
  no_email: "El proveedor de identidad no envió un correo válido.",
  inactive: "Tu cuenta de Warden está desactivada.",
  expired: "El inicio de sesión expiró. Intenta otra vez.",
};

/** "Entrar con SSO" block of the login page. `/login?org=<slug>` opens it with the organization filled in. */
export function SsoLogin({ next, lastOrg }: { next: string; /** Organization this browser used last time. */ lastOrg?: string }) {
  const [params] = useSearchParams();
  const initialOrg = (params.get("org") ?? "").trim();
  const errorCode = params.get("sso_error");
  const [open, setOpen] = useState(Boolean(initialOrg || errorCode));
  const [org, setOrg] = useState(initialOrg || lastOrg || "");
  const [going, setGoing] = useState(false);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const slug = org.trim().toLowerCase();
    if (!slug) return;
    go(slug);
  };
  const go = (slug: string) => {
    setGoing(true);
    rememberLogin({ method: "sso", org: slug });
    window.location.assign(ssoLoginUrl(slug, next !== "/" ? next : undefined));
  };

  if (!open) {
    return (
      <div className="access-sso">
        <div className="access-sso-divider">
          <span>o</span>
        </div>
        {lastOrg ? (
          <>
            {/* One click for the organization used last time; another one is a click away. */}
            <Button type="button" variant="outline" className="w-full" disabled={going} onClick={() => go(lastOrg)}>
              <Icon name="shield" size={15} /> Entrar con SSO de <strong>{lastOrg}</strong>
            </Button>
            <button type="button" className="link small mt-2 block w-full text-center" onClick={() => setOpen(true)}>
              Usar otra organización
            </button>
          </>
        ) : (
          <Button type="button" variant="outline" className="w-full" onClick={() => setOpen(true)}>
            <Icon name="shield" size={15} /> Entrar con SSO
          </Button>
        )}
      </div>
    );
  }

  return (
    <form className="access-sso is-open" onSubmit={submit}>
      <div className="access-sso-divider">
        <span>o</span>
      </div>
      <div className="field">
        <label className="field-label" htmlFor="sso-org">
          Entrar con SSO
        </label>
        <Input
          id="sso-org"
          
          placeholder="Identificador de la organización, p. ej. pattern"
          autoComplete="organization"
          autoCapitalize="none"
          spellCheck={false}
          value={org}
          onChange={(e) => setOrg(e.target.value)}
          required
          autoFocus={!initialOrg}
        />
        <p className="field-hint">Es la primera parte de las direcciones de tu organización en Warden: /pattern/…</p>
      </div>
      {errorCode && (
        <p className="form-error" role="alert">
          {SSO_ERRORS[errorCode] ?? "No se pudo iniciar sesión con SSO."}
        </p>
      )}
      <Button type="submit" className="w-full" disabled={going || !org.trim()}>
        <Icon name="shield" size={15} /> Continuar con SSO
      </Button>
    </form>
  );
}
