// "Transferir a otra organización": pick the destination, review what moves and what gets detached (preview),
// type the project's identifier to confirm, then show the result. Pattern admins only (see docs/ACCESS.md).
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { errorMessage } from "../../api";
import { useMe } from "../../session";
import { Field, Spinner } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { formatCount } from "../../lib/format";
import { Button, buttonVariants } from "../../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { NativeSelect } from "../../components/ui/native-select";
import { adminApi, type PlatformOrg, type TransferReport } from "./api";

type Step = "pick" | "review" | "done";

export function TransferProjectDialog({
  open,
  onOpenChange,
  org,
  project,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Current organization slug. */
  org: string;
  project: { slug: string; name: string };
  /** Called after a successful transfer (refresh lists, navigate...). */
  onDone?: (result: TransferReport) => void;
}) {
  const seesData = useMe().user.platformRole !== "manager";
  const [orgs, setOrgs] = useState<PlatformOrg[] | null>(null);
  const [target, setTarget] = useState("");
  const [slug, setSlug] = useState("");
  const [step, setStep] = useState<Step>("pick");
  const [report, setReport] = useState<TransferReport | null>(null);
  const [confirmText, setConfirmText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setStep("pick");
    setReport(null);
    setConfirmText("");
    setError(null);
    setSlug("");
    setTarget("");
    adminApi.organizations().then(setOrgs, (err) => setError(errorMessage(err)));
  }, [open]);

  const choices = (orgs ?? []).filter((o) => o.slug !== org);

  const review = async (e: FormEvent) => {
    e.preventDefault();
    if (!target) return;
    setBusy(true);
    setError(null);
    try {
      setReport(await adminApi.transferPreview(org, project.slug, target, slug.trim() || undefined));
      setStep("review");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const run = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await adminApi.transfer(org, project.slug, {
        targetOrg: target,
        confirm: confirmText.trim(),
        slug: slug.trim() || undefined,
      });
      setReport(result);
      setStep("done");
      onDone?.(result);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        {step === "pick" && (
          <form onSubmit={review} className="grid gap-4">
            <DialogHeader>
              <DialogTitle>Transferir «{project.name}» a otra organización</DialogTitle>
              <DialogDescription>
                El proyecto se lleva todos sus datos (issues, eventos, logs, métricas, IA, grabaciones) y conserva su DSN: las apps no
                cambian nada. Antes de confirmar verás qué se mueve y qué se desvincula.
              </DialogDescription>
            </DialogHeader>
            <Field label="Organización de destino" htmlFor="tr-target">
              {orgs === null && !error ? (
                <Spinner size={14} label="Cargando organizaciones" />
              ) : (
                <NativeSelect id="tr-target" value={target} onChange={(e) => setTarget(e.target.value)} required>
                  <option value="">Elige una organización…</option>
                  {choices.map((o) => (
                    <option key={o.slug} value={o.slug}>
                      {o.name} ({o.slug})
                    </option>
                  ))}
                </NativeSelect>
              )}
            </Field>
            <Field
              label="Identificador en el destino"
              htmlFor="tr-slug"
              hint={`Opcional: déjalo vacío para mantener «${project.slug}». Cámbialo si el destino ya tiene un proyecto con ese nombre.`}
            >
              <Input id="tr-slug" placeholder={project.slug} maxLength={50} value={slug} onChange={(e) => setSlug(e.target.value)} />
            </Field>
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Cancelar
              </Button>
              <Button type="submit" disabled={!target || busy}>
                {busy ? <Spinner size={14} /> : <Icon name="search" size={15} />} Revisar el cambio
              </Button>
            </DialogFooter>
          </form>
        )}

        {step === "review" && report && (
          <form onSubmit={run} className="grid gap-4">
            <DialogHeader>
              <DialogTitle>
                «{report.project.name}»: {report.from.name} → {report.to.name}
              </DialogTitle>
              <DialogDescription>Esto es lo que va a pasar. Todavía no se cambió nada.</DialogDescription>
            </DialogHeader>
            <TransferSummary report={report} />
            <Field
              label={
                <>
                  Escribe <code>{project.slug}</code> para confirmar
                </>
              }
              htmlFor="tr-confirm"
            >
              <Input id="tr-confirm" autoComplete="off" value={confirmText} onChange={(e) => setConfirmText(e.target.value)} />
            </Field>
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setStep("pick")} disabled={busy}>
                Atrás
              </Button>
              <Button type="submit" variant="destructive" disabled={confirmText.trim() !== project.slug || busy}>
                {busy ? <Spinner size={14} /> : <Icon name="arrowRightLeft" size={15} />} Transferir proyecto
              </Button>
            </DialogFooter>
          </form>
        )}

        {step === "done" && report && (
          <div className="grid gap-4">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <Icon name="checkCircle" size={18} className="text-brand-text" /> Proyecto transferido
              </DialogTitle>
              <DialogDescription>
                «{report.project.name}» ahora es de <strong>{report.to.name}</strong>. Se avisó por correo a los owners de las dos
                organizaciones y quedó en la auditoría.
              </DialogDescription>
            </DialogHeader>
            <TransferSummary report={report} done />
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Cerrar
              </Button>
              {/* A platform manager is data-blind: no link into the project itself. */}
              {seesData && (
                <Link
                  className={buttonVariants()}
                  to={`/${report.to.slug}/${report.project.slug}`}
                  onClick={() => onOpenChange(false)}
                >
                  Abrir el proyecto en {report.to.name}
                </Link>
              )}
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** What moves (counts), what changes (detached / copied, with the reason) and the notes. */
export function TransferSummary({ report, done = false }: { report: TransferReport; done?: boolean }) {
  const moves = report.moves.filter((m) => m.count > 0);
  return (
    <div className="transfer-summary">
      <section>
        <h3 className="sub-title">{done ? "Se movió con el proyecto" : "Se mueve con el proyecto"}</h3>
        {moves.length === 0 ? (
          <p className="muted small">El proyecto no tiene datos todavía.</p>
        ) : (
          <dl className="transfer-moves">
            {moves.map((m) => (
              <div key={m.key}>
                <dt>{m.label}</dt>
                <dd>{formatCount(m.count)}</dd>
              </div>
            ))}
          </dl>
        )}
      </section>
      <section>
        <h3 className="sub-title">{done ? "Lo que cambió" : "Lo que cambia"}</h3>
        {report.changes.length === 0 ? (
          <p className="muted small">Nada más: no hay equipos, personas ni integraciones que ajustar.</p>
        ) : (
          <ul className="transfer-changes">
            {report.changes.map((c) => (
              <li key={c.key}>
                <span className="transfer-count">{formatCount(c.count)}</span>
                <span>
                  <strong>{c.label}</strong>
                  {c.detail && <span className="muted small"> · {c.detail}</span>}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
      {report.warnings.length > 0 && (
        <ul className="transfer-notes">
          {report.warnings.map((w) => (
            <li key={w}>
              <Icon name="info" size={14} /> <span>{w}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
