import { Term } from "../../components/Term";

/**
 * A3: "Sin publicar" was ambiguous. A release without `dateReleased` simply has not been finalized
 * (`sentry-cli releases finalize`); events still arrive. The label says that, and the tooltip (Radix, portalled,
 * so a table's overflow can't clip it) explains it. Keyboard reachable.
 */
export function UnreleasedHint() {
  return (
    <span className="rel-unreleased">
      <Term
        tip={
          <>
            Aún nadie marcó esta versión como publicada (<code>sentry-cli releases finalize</code>). Los eventos llegan igual;
            finalizarla fija la fecha de publicación.
          </>
        }
      >
        Sin finalizar
      </Term>
    </span>
  );
}
