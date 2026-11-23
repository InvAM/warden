import { useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "../../api";
import { useOrg, useProject, useMe } from "../../session";
import { ErrorState, Field, LoadingBlock, RelTime, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { useConfirm, useToast } from "../../components/feedback";
import { useAsync } from "../../lib/hooks";
import { formatCount } from "../../lib/format";
import { shortDateTime } from "../../lib/time";
import { SettingsCard } from "../../pages/ProjectSettings";
import { privacyApi, type DataKind, type PrivacySettings, type PurgeJob, type PurgeStatus } from "./api";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { CheckboxInput } from "../../components/ui/checkbox";

const STATUS_LABEL: Record<PurgeStatus, string> = {
  pending: "Pendiente",
  running: "En curso",
  done: "Completada",
  failed: "Fallida",
};
const POLL_MS = 4000;
const DAY = 24 * 3600 * 1000;

/** `Date` -> value of an <input type="datetime-local"> (local time, minutes). */
function toLocalInput(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function PurgeCard({ settings }: { settings: PrivacySettings }) {
  const platformAdmin = useMe().user.platformRole === "admin";
  const { org } = useOrg();
  const { project } = useProject();
  const jobs = useAsync(() => privacyApi.purges(org.slug, project.slug), [org.slug, project.slug]);
  const active = (jobs.data?.results ?? []).some((j) => j.status === "pending" || j.status === "running");
  const { reload } = jobs;
  useEffect(() => {
    if (!active) return;
    const t = setInterval(reload, POLL_MS);
    return () => clearInterval(t);
  }, [active, reload]);

  return (
    <SettingsCard
      id="purgar"
      title="Purgar datos"
      tone="danger"
      description="Elimina definitivamente los datos del proyecto en un rango de fechas. La purga se procesa en segundo plano, por lotes, y queda registrada en la auditoría."
    >
      {settings.canEdit && platformAdmin ? (
        <PurgeForm kinds={settings.dataKinds} onCreated={reload} />
      ) : (
        <p className="muted small">Solo Pattern (administrador de la plataforma) puede purgar datos, para que lo recibido siga siendo verificable.</p>
      )}
      <h3 className="sub-title pv-jobs-title">Purgas</h3>
      {jobs.error && !jobs.data ? (
        <ErrorState message={jobs.error} onRetry={jobs.reload} />
      ) : !jobs.data ? (
        <LoadingBlock rows={2} />
      ) : jobs.data.results.length === 0 ? (
        <p className="muted small">Todavía no se ha purgado nada.</p>
      ) : (
        <JobTable jobs={jobs.data.results} kinds={settings.dataKinds} />
      )}
    </SettingsCard>
  );
}

function PurgeForm({ kinds, onCreated }: { kinds: DataKind[]; onCreated: () => void }) {
  const { org } = useOrg();
  const { project } = useProject();
  const toast = useToast();
  const confirm = useConfirm();
  const environments = useAsync(() => api.environments(org.slug, project.slug), [org.slug, project.slug]);
  const [from, setFrom] = useState(() => toLocalInput(new Date(Date.now() - 30 * DAY)));
  const [to, setTo] = useState(() => toLocalInput(new Date()));
  const [environment, setEnvironment] = useState("");
  const [selected, setSelected] = useState<string[]>(() => kinds.map((k) => k.id));
  const [userId, setUserId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const erasing = userId.trim() !== "";
  const eventsKind = kinds.find((k) => k.supportsUser);
  const effective = erasing ? kinds.filter((k) => k.supportsUser && selected.includes(k.id)) : kinds.filter((k) => selected.includes(k.id));
  const skipped = environment ? effective.filter((k) => !k.supportsEnvironment) : [];

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const fromDate = new Date(from);
    const toDate = new Date(to);
    if (Number.isNaN(fromDate.getTime()) || Number.isNaN(toDate.getTime()) || fromDate >= toDate) {
      setError("Revisa el rango: «Desde» debe ser anterior a «Hasta».");
      return;
    }
    if (effective.length === 0) {
      setError(erasing ? "Borrar un usuario sólo aplica a «Eventos de error»: márcalo." : "Elige al menos un tipo de dato.");
      return;
    }
    const ok = await confirm({
      title: erasing ? "¿Borrar los eventos de este usuario?" : "¿Purgar los datos del rango?",
      body: (
        <>
          Se eliminarán <strong>{effective.map((k) => k.label.toLowerCase()).join(", ")}</strong> del {shortDateTime(fromDate.toISOString())} al{" "}
          {shortDateTime(toDate.toISOString())}
          {environment && (
            <>
              {" "}
              en el entorno <code>{environment}</code>
            </>
          )}
          {erasing && (
            <>
              {" "}
              con <code>user.id</code> = <code>{userId.trim()}</code>
            </>
          )}
          {" "}(no se puede deshacer).
        </>
      ),
      confirmLabel: "Purgar datos",
      danger: true,
      requireText: project.slug,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await privacyApi.createPurge(org.slug, project.slug, {
        from: fromDate.toISOString(),
        to: toDate.toISOString(),
        environment,
        kinds: effective.length === kinds.length ? [] : effective.map((k) => k.id),
        userId: userId.trim(),
        confirm: project.slug,
      });
      toast.success("Purga en cola: se procesará en segundo plano");
      setUserId("");
      onCreated();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="pv-purge-form" onSubmit={submit}>
      <div className="pv-purge-grid">
        <Field label="Desde" htmlFor="pv-from">
          <Input id="pv-from" type="datetime-local" value={from} onChange={(e) => setFrom(e.target.value)} required />
        </Field>
        <Field label="Hasta" htmlFor="pv-to">
          <Input id="pv-to" type="datetime-local" value={to} onChange={(e) => setTo(e.target.value)} required />
        </Field>
        <Field label="Entorno" htmlFor="pv-env">
          <NativeSelect id="pv-env" value={environment} onChange={(e) => setEnvironment(e.target.value)}>
            <option value="">Todos los entornos</option>
            {(environments.data ?? []).map((env) => (
              <option key={env} value={env}>
                {env}
              </option>
            ))}
          </NativeSelect>
        </Field>
      </div>
      <fieldset className="pv-kinds">
        <legend className="field-label">Tipos de datos</legend>
        {kinds.map((k) => (
          <label key={k.id} className={`pv-kind${erasing && !k.supportsUser ? " is-disabled" : ""}`}>
            <CheckboxInput
              checked={selected.includes(k.id)}
              disabled={erasing && !k.supportsUser}
              onChange={(e) => setSelected((s) => (e.target.checked ? [...s, k.id] : s.filter((id) => id !== k.id)))}
            />
            {k.label}
          </label>
        ))}
      </fieldset>
      {skipped.length > 0 && (
        <p className="field-hint">
          {skipped.map((k) => k.label).join(", ")} no tienen entorno: con un entorno elegido no se tocan.
        </p>
      )}
      {eventsKind && (
        <Field
          label="Borrar un usuario (opcional)"
          htmlFor="pv-user"
          hint={
            <>
              Elimina sólo los eventos de error cuyo <code>user.id</code> sea este valor, dentro del rango. Los eventos sin <code>user.id</code> no se
              pueden asociar a una persona.
            </>
          }
        >
          <Input
            id="pv-user"
            className="font-mono text-[13px]"
            value={userId}
            maxLength={200}
            placeholder="user.id"
            autoComplete="off"
            onChange={(e) => setUserId(e.target.value)}
          />
        </Field>
      )}
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <div className="form-actions">
        <Button type="submit" variant="destructive" disabled={busy}>
          {busy ? <Spinner size={14} /> : <Icon name="trash" size={15} />} Purgar…
        </Button>
        <span className="muted small">
          Te pediremos escribir <code>{project.slug}</code> para confirmar.
        </span>
      </div>
    </form>
  );
}

function JobTable({ jobs, kinds }: { jobs: PurgeJob[]; kinds: DataKind[] }) {
  const label = (id: string) => kinds.find((k) => k.id === id)?.label ?? id;
  return (
    <div className="table-scroll">
      <table className="data-table pv-jobs">
        <thead>
          <tr>
            <th scope="col">Estado</th>
            <th scope="col">Rango</th>
            <th scope="col">Filtros</th>
            <th scope="col">Eliminados</th>
            <th scope="col">Solicitada</th>
          </tr>
        </thead>
        <tbody>
          {jobs.map((job) => (
            <tr key={job.id}>
              <td>
                <span className={`pv-status pv-status-${job.status}`}>
                  {(job.status === "pending" || job.status === "running") && <Spinner size={11} />}
                  {STATUS_LABEL[job.status]}
                </span>
                {job.error && <div className="form-error small">{job.error}</div>}
              </td>
              <td className="pv-nowrap small">
                {shortDateTime(job.from)}
                <br />
                {shortDateTime(job.to)}
              </td>
              <td className="small">
                {job.kinds.length ? job.kinds.map(label).join(", ") : "Todos los datos"}
                {job.environment && (
                  <div>
                    Entorno <code>{job.environment}</code>
                  </div>
                )}
                {job.eraseUser && (
                  <div>
                    Usuario <code>{job.userId ?? "—"}</code>
                  </div>
                )}
              </td>
              <td className="small">
                <strong>{formatCount(job.total)}</strong>
                {Object.entries(job.counts)
                  .filter(([k]) => k !== "issues")
                  .map(([k, n]) => (
                    <div key={k} className="muted">
                      {label(k)}: {formatCount(n)}
                    </div>
                  ))}
                {job.counts.issues ? <div className="muted">Issues vacíos: {formatCount(job.counts.issues)}</div> : null}
              </td>
              <td className="small">
                <RelTime value={job.createdAt} />
                {job.requestedBy && <div className="muted">{job.requestedBy.name || job.requestedBy.email}</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
