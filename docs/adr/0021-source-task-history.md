# Source task history is a work-check snapshot

A source-linked Task can show an «История» of the external item's events. It comes from a dedicated work-check endpoint of the Source module (`GET /api/workcheck/{npp}/` for razr) with the date, user name, status and comment of each event, not from the item's own `log` field in the task body.

The host snapshots the events into a `task_history` table at Import and at Refresh from source (newest first), and the «История» tab in the Task dialog is read-only and shown only for source-linked Tasks. History is not fetched live on every open.

**Status:** accepted

## Alternatives rejected

- Reuse the task body's `log` field — that is the item's own work log and does not carry the user names and statuses the work-check endpoint returns.
- Fetch history live each time the dialog opens — this adds latency and requires the module to be reachable. A snapshot matches the existing Import/Refresh model (data is snapshotted once, then browsed offline).

## Consequences

- History is a point-in-time snapshot: it changes only on Import or «Обновить из источника». Backfill of existing Tasks happens only through «Обновить из источника».
- `task_history` rows are removed together with the source link (`clear_task_source_links`).
- Comment is never taken from the history; it remains a personal Task field.
