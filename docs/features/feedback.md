# User feedback

App: `backend/feedback/` · Frontend: `frontend/src/features/feedback/`

End users can leave comments about an error from any Sentry SDK. Every ingestion path stores a `UserFeedback`
row; when it references an error event (`event_id` / `associated_event_id`) it is linked to that event's issue,
whether the event arrived **before** (looked up at ingestion) or **after** (the `register_event_stored` hook links
pending feedback and copies the event's environment/release when the feedback had none).

## Ingestion paths (Sentry-SDK compatible)

| Path | Sent by | Notes |
| --- | --- | --- |
| Envelope item `feedback` | JS SDK ≥ 8 feedback widget (`feedbackIntegration`), `Sentry.captureFeedback()`, other SDKs' `captureFeedback` | Payload is an event; the text lives in `contexts.feedback` `{message, contact_email, name, url, associated_event_id, replay_id, source}`. The feedback event's `event_id` is the dedup key (SDK retries are stored once). Name/email fall back to `user.name/username` / `user.email`. |
| Envelope item `user_report` | Legacy `captureUserFeedback` (mobile, .NET, Python transport, ...) | `{event_id, name, email, comments}`. |
| `GET /api/embed/error-page/?dsn=<dsn>&eventId=<id>` | `Sentry.showReportDialog()` | Returns the dialog **JavaScript** (`application/javascript`, `Access-Control-Allow-Origin: *` because the SDK loads it with `crossOrigin="anonymous"`). The dialog lives in a shadow root, posts `__sentry_reportdialog_closed__` to `window` on close (so the SDK's `onClose` fires) and is Spanish by default; `lang=en*` switches to English. Supported options: `name`, `email` (prefill; the SDK sends `user.name/email` that way), `title`, `subtitle`, `subtitle2`, `labelName`, `labelEmail`, `labelComments`, `labelClose`, `labelSubmit`, `errorGeneric`, `errorFormEntry`, `successMessage`. `&format=html` returns a standalone HTML page with the same dialog. Invalid/missing DSN → 401, unknown project → 404, bad `eventId` → 400. |
| `POST /api/embed/error-page/?dsn=...&eventId=...` | The dialog's form | Body `application/x-www-form-urlencoded` (or JSON) `name, email, comments` — all required. `200 {}`; `400 {"detail", "errors": {field: message}}`; `429` with `Retry-After`. The page URL comes from `Referer`. |
| `POST /api/0/projects/{org}/{project}/user-feedback/` | Sentry's legacy user-feedback API | Header `Authorization: DSN <dsn>`. Body JSON `{event_id, name?, email, comments}`. Responds like Sentry's UserReport serializer: `{id, eventID, name, email, comments, dateCreated, user: null, event: {id, eventID}, issue: {id, shortId} | null}`. The DSN's project must match `{org}/{project}` (else 404). |

Legacy reports (`user_report`, crash dialog, API) keep one row per event: a second report about the same
`event_id` updates the first one, as Sentry does.

### Limits (spam and size)

- Per client IP: `WARDEN_FEEDBACK_RATE_PER_IP` per minute (default **10**); per DSN key: `WARDEN_FEEDBACK_RATE_PER_KEY`
  per minute (default **120**); `0` disables a limit. Counters live in the DB (`FeedbackRateWindow`, shared by all
  gunicorn workers) and are pruned hourly. Over the limit: envelope items are dropped silently (the rest of the
  envelope is still accepted); the dialog and the API answer `429`.
- Sizes: message 4096 chars (API/dialog reject longer, envelope items are truncated), name 128, email 254 (invalid
  emails are dropped in envelopes, rejected in the dialog/API), URL 1000, user agent 500. Envelope feedback items
  larger than `WARDEN_MAX_EVENT_SIZE` (1 MB) and dialog bodies over 64 KB are rejected.
- Retention: feedback older than `WARDEN_FEEDBACK_RETENTION_DAYS` (default **90**) is deleted by the worker
  (`feedback.cleanup`, hourly). Deleting an issue keeps its feedback (the link becomes null).

These settings are read from Django settings if defined, otherwise from the environment.

## Model

`UserFeedback`: `project`, `feedback_id` (unique per project), `event_id` (associated error event, may be empty),
`issue` (nullable, `SET_NULL`), `source` ∈ `widget | user_report | crash_report | api`, `status` ∈
`unresolved | resolved | archived`, `name`, `email`, `message`, `url`, `environment`, `release`, `user_agent`,
`replay_id`, `data` (JSON: `user`, `tags`, `sdk`, `feedbackSource`, `platform`), `created_at`, `received_at`.
Indexes: (project, status, created_at), (project, event_id), (issue, created_at).

## Web API (session auth)

```
Feedback = {id, feedbackId, eventId|null, issue: {id, shortId, title, status}|null, source, status, name, email,
            message, url|null, environment|null, release|null, userAgent|null, replayId|null,
            user: object|null, tags: [k, v][], sdk: {name, version}|null, createdAt, receivedAt}
```

- `GET /api/orgs/{org}/projects/{project}/feedback?status=unresolved|resolved|archived|all&query=&environment=&source=&issue=<id>&linked=true|false&page=&limit=`
  → `{results: Feedback[], total, page, pages, counts: {unresolved, resolved, archived}}` (newest first; default
  `status=unresolved`; `query` matches message/email/name/URL or an exact event id).
- `PATCH .../feedback {ids: number[], status}` (member+) → `{updated}`
- `GET .../feedback/{id}` → `Feedback`; `PATCH .../feedback/{id} {status}` (member+) → `Feedback`;
  `DELETE .../feedback/{id}` (admin+) → 204
- `GET .../feedback/counts?issues=1,2,3` → `{"<issueId>": n}` (for issue lists; max 200 ids)

Non-members get 404, missing session 401, insufficient role 403.

## UI

- Project nav **Feedback** (`/:org/:project/feedback`): status tabs with counts, search, environment / origin /
  "linked to issue" filters, bulk resolve/archive, per-item resolve/archive/reopen, delete (admins), links to the
  issue and the exact event (`?event=<id>`), page URL, browser summary, release/environment chips.
- Issue sidebar card **Feedback de usuarios** (latest 4 + "Ver todo" → list filtered by issue).

## SDK compatibility (verified)

- `@sentry/browser` **11.7.0** CDN bundle (`bundle.feedback.min.js`) in headless Chrome: `showReportDialog()` (dialog
  loaded, prefilled from `user`, submitted, `onClose` fired), the feedback widget form (`feedbackIntegration` →
  `createForm()` → submit) and `captureFeedback({associatedEventId})` — all stored and linked to the issue.
- `sentry-python` 2.72 has no `capture_feedback`; `tests/test_feedback_sdk.py` sends `user_report` and `feedback`
  envelope items through the SDK's own transport against a live server.

## Limitations

- Screenshots attached by the widget (`attachment` items) are not stored.
- The crash dialog accepts posts from any origin (Sentry restricts them to the project's allowed domains, which
  Warden does not model); the rate limits are the protection.
- Feedback without an `event_id` is not grouped into issues (Sentry creates "feedback issues"; Warden lists them
  on the Feedback page only).
- No feedback count column on the issue list yet (the `counts` endpoint is ready for it).
