import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMe, useSession } from "../../session";
import { LogoMark } from "../../components/Logo";
import { CopyButton, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useDocumentTitle } from "../../lib/hooks";
import { Button } from "../../components/ui/button";

/**
 * Signed in, but not in any organization yet: organizations are created by Pattern, people are invited.
 * N3: say what happened, who can fix it (with a ready-to-send message) and let them re-check with clear feedback.
 */
export function NoOrganizationPage() {
  useDocumentTitle("Sin organización");
  const me = useMe();
  const { logout, refresh } = useSession();
  const navigate = useNavigate();
  const firstName = (me.user.name || "").split(" ")[0];
  const [checking, setChecking] = useState(false);
  const [checkedAt, setCheckedAt] = useState<Date | null>(null);
  const domain = me.user.email.split("@")[1] ?? "";
  const message =
    `Hola, ¿me puedes dar acceso a nuestra organización en Warden? ` +
    `Invítame con ${me.user.email} desde Configuración → Organización → Miembros` +
    (domain ? `, o agrega el dominio ${domain} en Seguridad → Dominios y Pattern.` : ".");

  const recheck = async () => {
    setChecking(true);
    try {
      const fresh = await refresh();
      // When an invitation exists, the session now has an organization and the app moves on by itself.
      if (fresh && fresh.organizations.length > 0) navigate("/", { replace: true });
      else setCheckedAt(new Date());
    } finally {
      setChecking(false);
    }
  };

  return (
    <div className="onboard">
      <div className="onboard-card">
        <LogoMark size={48} />
        <h1 className="onboard-title">{`Hola${firstName ? `, ${firstName}` : ""}. Aún no estás en ninguna organización`}</h1>
        <p className="muted">
          En Warden las organizaciones las crea Pattern y cada una invita a su gente. Pide al responsable de tu organización que te
          invite con <strong>{me.user.email}</strong>, o que agregue el dominio de tu correo en «Seguridad → Dominios y Pattern».
        </p>
        <div className="noorg-message">
          <p className="noorg-message-text">{message}</p>
          <CopyButton text={message} label="Copiar mensaje" />
        </div>
        <Button type="button" size="lg" className="w-full" onClick={recheck} disabled={checking} aria-describedby="noorg-status">
          {checking ? <Spinner size={14} /> : <Icon name="refresh" size={15} />} {checking ? "Revisando…" : "Ya me invitaron: volver a revisar"}
        </Button>
        <p id="noorg-status" className="muted small noorg-status" role="status">
          {checkedAt &&
            `Revisado a las ${checkedAt.toLocaleTimeString("es-PE", { hour: "2-digit", minute: "2-digit" })}: todavía no hay una invitación para ${me.user.email}. Si te invitaron con otro correo, cierra sesión y entra con ese.`}
        </p>
        <div className="onboard-foot">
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
        </div>
      </div>
    </div>
  );
}
