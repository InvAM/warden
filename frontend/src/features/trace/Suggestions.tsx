// "Mejoras sugeridas" of an error: code-quality rules over its stack trace, plus rules measured on the real file
// when the project has a GitHub repository with a code mapping (loaded on demand, cached by the server).
import { Link } from "react-router-dom";
import { Icon } from "../../components/Icon";
import { useAsync } from "../../lib/hooks";
import { cn } from "../../lib/cn";
import { traceApi, type Suggestion } from "./api";
import "./traza.css";

export function Suggestions({ org, project, eventId, items }: { org: string; project: string; eventId: string; items: Suggestion[] }) {
  const repo = useAsync(() => traceApi.repoQuality(org, project, eventId).catch(() => null), [org, project, eventId]);
  const fromRepo = repo.data?.suggestions ?? [];
  // A measured rule replaces the estimate of the same kind for the same file.
  const measured = new Set(fromRepo.map((s) => `${s.id}:${(s.file ?? "").split("/").pop()}`));
  const all = [...fromRepo, ...items.filter((s) => !measured.has(`${s.id}:${(s.file ?? "").split("/").pop()}`))];
  if (all.length === 0 && (repo.loading || repo.data?.available)) {
    return repo.loading ? null : <p className="muted small">Sin mejoras que sugerir para este error.</p>;
  }
  return (
    <div className="sg">
      {all.length === 0 ? (
        <p className="muted small">Sin mejoras que sugerir a partir del stack trace.</p>
      ) : (
        <ul className="sg-list">
          {all.map((s, i) => (
            <li key={`${s.id}-${i}`} className={cn("sg-item", `is-${s.severity}`)}>
              <span className="sg-ico" aria-hidden="true">
                <Icon name={s.severity === "warn" ? "alert" : "sparkles"} size={14} />
              </span>
              <div className="min-w-0">
                <p className="sg-title">
                  {s.title}
                  {s.source === "repo" && <span className="sg-tag">medido en el repositorio</span>}
                  {s.exact === false && <span className="sg-tag">estimado</span>}
                </p>
                <p className="sg-detail">{renderInlineCode(s.detail)}</p>
                {(s.file || s.function) && (
                  <p className="sg-where">
                    {s.file && <code>{s.file}{s.line ? `:${s.line}` : ""}</code>}
                    {s.function && <> · <code>{s.function}</code></>}
                    {s.url && (
                      <a className="link" href={s.url} target="_blank" rel="noreferrer">
                        Abrir en GitHub
                      </a>
                    )}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      {repo.data && !repo.data.available && (
        <p className="sg-hint">
          <Icon name="branch" size={14} />
          <span>
            Estas sugerencias salen solo del stack trace. Vincula el repositorio de GitHub y su ruta de código para medir el archivo completo
            (líneas exactas, funciones largas, niveles anidados).{" "}
            <Link className="link" to={`/${org}/${project}/repositories`}>
              Vincular repositorio
            </Link>
          </span>
        </p>
      )}
    </div>
  );
}

/** `code` spans inside the Spanish sentences of the rules. */
function renderInlineCode(text: string) {
  return text.split(/(`[^`]+`)/g).map((part, i) => (part.startsWith("`") ? <code key={i}>{part.slice(1, -1)}</code> : part));
}
