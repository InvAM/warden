// Pattern people (platform roles) shown next to organization members: tags and picker lists. Kept free of page
// imports so any feature can use it. See docs/ACCESS.md.
import type { Member, MembersResponse, PlatformRole } from "../../api";
import { Icon } from "../../components/Icon";
import { Badge } from "../../components/ui/badge";

export const PLATFORM_ROLE_LABEL: Record<PlatformRole, string> = {
  admin: "Pattern Admin",
  supervisor: "Pattern Supervisor",
  manager: "Gestor de plataforma",
};

/** "Pattern" marker next to someone acting through the platform (audit log, member lists). */
export function PatternTag({ role }: { role?: PlatformRole | null }) {
  return (
    <Badge variant="outline" className="platform-tag" title={role ? PLATFORM_ROLE_LABEL[role] : "Pattern"}>
      <Icon name="shieldCheck" size={12} /> Pattern
    </Badge>
  );
}


/**
 * People to offer in pickers: the organization's members (not expired) plus Pattern people with the given platform
 * roles, after them. Pattern admins can be assignees and monitor owners; supervisors are read-only, so they are only
 * offered as notification recipients. Teams stay member-only.
 */
export function pickableMembers(
  res: MembersResponse | null | undefined,
  roles: PlatformRole[] = ["admin", "supervisor"],
): Member[] {
  if (!res) return [];
  const members = res.members.filter((m) => !m.expired);
  const ids = new Set(members.map((m) => m.userId));
  const pattern = (res.platform ?? [])
    .filter((p) => roles.includes(p.platformRole) && !ids.has(p.userId))
    .map(
      (p): Member => ({
        userId: p.userId,
        email: p.email,
        name: p.name,
        picture: p.picture ?? "",
        role: p.platformRole === "admin" ? "owner" : "viewer",
        joinedAt: "",
        platformRole: p.platformRole,
      }),
    );
  return [...members, ...pattern];
}
