// Manual end-to-end check of Warden's cron monitors with the official Node SDK.
// Usage (see docs/features/monitors.md):
//   npm install --no-audit --no-fund && WARDEN_DSN=http://<key>@127.0.0.1:8105/<project_id> npm start
import * as Sentry from "@sentry/node";

const dsn = process.env.WARDEN_DSN;
if (!dsn) {
  console.error("Set WARDEN_DSN to a Warden project DSN.");
  process.exit(2);
}

Sentry.init({
  dsn,
  environment: process.env.WARDEN_ENV || "node-e2e",
  release: "node-e2e@1.0.0",
  tracesSampleRate: 0,
});

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// 1. A successful job: in_progress + ok, monitor upserted from the config.
await Sentry.withMonitor(
  "node-backup",
  async () => {
    await sleep(300);
  },
  {
    schedule: { type: "crontab", value: "*/5 * * * *" },
    checkinMargin: 2,
    maxRuntime: 10,
    timezone: "America/Lima",
    failureIssueThreshold: 1,
    recoveryThreshold: 1,
  },
);

// 2. A failing job: in_progress + error (the error is re-thrown by withMonitor).
try {
  await Sentry.withMonitor(
    "node-failing",
    async () => {
      throw new Error("job failed");
    },
    { schedule: { type: "interval", value: 30, unit: "minute" } },
  );
} catch {
  // expected
}

// 3. Manual check-ins.
const checkInId = Sentry.captureCheckIn(
  { monitorSlug: "node-manual", status: "in_progress" },
  { schedule: { type: "interval", value: 1, unit: "hour" }, maxRuntime: 5 },
);
await sleep(200);
Sentry.captureCheckIn({ checkInId, monitorSlug: "node-manual", status: "ok", duration: 1.5 });

const flushed = await Sentry.flush(10000);
console.log(JSON.stringify({ flushed, manualCheckInId: checkInId }));
