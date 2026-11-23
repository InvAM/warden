// Manual check: @sentry/node + @sentry/profiling-node 11.x against a running Warden.
//
//   cd scripts/profiling-node-e2e && npm ci
//   WARDEN_DSN=http://<key>@127.0.0.1:8014/<project_id> npm start
//
// @sentry/node sends envelopes with `Transfer-Encoding: chunked`: run Warden under gunicorn (production
// setup), not `manage.py runserver`, whose WSGI server does not de-chunk request bodies (it answers 400).
//
// @sentry/profiling-node 11 only implements *continuous* profiling (`profile_chunk` items, format v2);
// transaction-based profiling (`profilesSampleRate`) was removed from the Node SDK. This script runs both
// lifecycles: "manual" (startProfiler/stopProfiler around CPU-bound work) and, with PROFILE_LIFECYCLE=trace,
// profiling while spans are active. Set CAPTURE_FILE=out.json to also dump the sent profile chunks (that is
// how backend/tests/fixtures/profiling/node_profile_chunk.json was captured; local paths were then replaced
// by /srv/shop-node).
import { writeFileSync } from "node:fs";
import * as Sentry from "@sentry/node";
import { nodeProfilingIntegration } from "@sentry/profiling-node";

const dsn = process.env.WARDEN_DSN;
if (!dsn) {
  console.error("Set WARDEN_DSN to a Warden project DSN.");
  process.exit(1);
}
const lifecycle = process.env.PROFILE_LIFECYCLE === "trace" ? "trace" : "manual";
const captured = [];

function capturingTransport(options) {
  const transport = Sentry.makeNodeTransport(options);
  return {
    send(envelope) {
      for (const [header, payload] of envelope[1]) {
        if (header.type === "profile_chunk") captured.push({ headers: header, payload });
      }
      return transport.send(envelope);
    },
    flush: (timeout) => transport.flush(timeout),
  };
}

Sentry.init({
  dsn,
  release: "shop-node@2.3.0",
  environment: "e2e",
  tracesSampleRate: 1.0,
  profileSessionSampleRate: 1.0,
  profileLifecycle: lifecycle,
  integrations: [nodeProfilingIntegration()],
  transport: capturingTransport,
});

function fib(n) {
  return n < 2 ? n : fib(n - 1) + fib(n - 2);
}

function computeTaxes(n) {
  let total = 0;
  for (let i = 0; i < n; i++) total += (i * i) % 7;
  return total;
}

function renderReceipt() {
  let out = "";
  for (let i = 0; i < 200_000; i++) out += String(i);
  return out.length;
}

function handleCheckout() {
  fib(27);
  computeTaxes(20_000_000);
  renderReceipt();
}

if (lifecycle === "manual") {
  Sentry.profiler.startProfiler();
  for (let i = 0; i < 3; i++) handleCheckout();
  Sentry.profiler.stopProfiler();
} else {
  for (let i = 0; i < 3; i++) {
    Sentry.startSpan({ name: "POST /checkout", op: "http.server" }, () => handleCheckout());
  }
}

await Sentry.flush(10_000);
// Stopping the profiler sends the chunk asynchronously: give it a moment, then flush again.
await new Promise((resolve) => setTimeout(resolve, 1500));
await Sentry.flush(10_000);
console.log(`profile chunks sent: ${captured.length} (lifecycle ${lifecycle})`);
if (process.env.CAPTURE_FILE && captured.length) {
  writeFileSync(process.env.CAPTURE_FILE, JSON.stringify(captured[0]));
  console.log(`first chunk written to ${process.env.CAPTURE_FILE}`);
}
