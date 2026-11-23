import { canSeeAdminPages } from "../../api";
import { useOrg } from "../../session";
import { RouteTabs } from "../../components/RouteTabs";

/** Sub-navigation shared by the organization settings pages. */
export function OrgSettingsNav() {
  const { org, role } = useOrg();
  const base = `/${org.slug}/settings`;
  const admin = canSeeAdminPages(role, org.platform);
  return (
    <RouteTabs
      label="Secciones de la organización"
      items={[
        { to: base, label: "General y miembros", icon: "users", end: true },
        { to: `${base}/teams`, label: "Equipos", icon: "building" },
        ...(admin
          ? [
              { to: `${base}/security`, label: "Seguridad", icon: "shield" as const },
              { to: `${base}/audit`, label: "Auditoría", icon: "logs" as const },
            ]
          : []),
        { to: `${base}/tokens`, label: "Tokens de API", icon: "key" },
        { to: `${base}/integrations`, label: "Integraciones", icon: "link" },
      ]}
    />
  );
}
