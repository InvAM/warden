import { useContext, type ReactNode } from "react";
import { OrgContext, useCanWrite } from "../session";
import { Icon } from "./Icon";
import { Badge } from "./ui/badge";

/** Renders `children` only for people who may write in this organization (not viewers or Pattern supervisors). */
export function RequireWrite({ children, fallback = null }: { children: ReactNode; fallback?: ReactNode }) {
  return <>{useCanWrite() ? children : fallback}</>;
}

/** Subtle marker shown where a page's main actions are hidden for read-only roles. */
export function ReadOnlyBadge({ label = "Solo lectura" }: { label?: string }) {
  return (
    <Badge variant="outline" className="gap-1" title="Tu rol permite ver, no cambiar">
      <Icon name="eye" size={13} /> {label}
    </Badge>
  );
}

/** Top-bar marker on every organization page for read-only roles (nothing outside an organization). */
export function ReadOnlyIndicator() {
  const ctx = useContext(OrgContext);
  if (!ctx || ctx.role !== "viewer") return null;
  const label = ctx.org.platform === "supervisor" ? "Supervisión (solo lectura)" : "Solo lectura";
  return <ReadOnlyBadge label={label} />;
}
