# Monitor Hub + Glyphscape + Bt-Safe-Backup integration draft

Date: 2026-12-16

## Implemented in isolated source copies

### Monitor Hub
- Schema 15 -> 16 additive migration.
- Separate `backup_token` table storing only SHA-256 token hashes.
- `backup_history` with per-node event idempotency and node-delete cascade.
- Append-only report API with a dedicated Bearer token.
- Public summaries omit all detailed fields.
- Admin-only detailed history endpoint and admin token create/rotate/revoke endpoints.
- Admin node list gets a key action that generates a new token and copies it once.
- Older database backups are allowed to lack the new tables and are migrated before restore comparison.

### Glyphscape
- Public node cards and table rows show latest website/database backup date and success/failure only.
- Node detail adds a `备份记录` tab only when the current session is an authenticated admin.
- Detailed records are fetched from the Admin-protected endpoint; when the session is no longer admin, the tab and cached detail data are cleared.

### Bt-Safe-Backup
- Version 0.1.3 draft.
- New independent `monitor_sync_queue` table; original `backup_history` schema is unchanged.
- Queue insertion happens after a completed history update and is guarded so queue failure does not roll back the original backup history.
- Independent five-minute cron file; retries use capped exponential backoff and stable event IDs.
- HTTPS-only Hub URL validation; token is masked in the UI and stored with mode 0600.
- No backup contents, FTP/DB credentials, Telegram token, or SHA-256 original are sent. Filename is basename only; common secrets and absolute paths are redacted from error text.

## Checks completed

- All three input ZIP archives passed `zipfile.testzip()`.
- Python `py_compile`/`compileall` passed for the modified plugin.
- Added a non-overlapping sender lock for the independent sync worker; uninstall now removes both plugin-owned cron files.
- Isolated plugin integration tests passed for queue persistence, basename-only filenames, secret/path redaction, HTTPS Bearer delivery, successful acknowledgement, and retry scheduling after a simulated network failure.
- SQLite migration/query tests passed for v15→v16 additive tables, idempotent event IDs, latest-per-category public summaries, private-node exclusion, summary field privacy, and node-delete cascade.
- TypeScript/JSX transpile parse passed for all modified Glyphscape components and the Hub admin Nodes page; plugin inline JavaScript and installer shell syntax checks passed.
- Plugin outbox opt-in, unchanged original history schema, metadata privacy, HTTPS delivery, and retry/backoff tests passed with a mocked transport.
- Hub SQLite schema creation, public-summary privacy, duplicate event uniqueness, and node-delete cascade passed using Python SQLite.
- Glyphscape existing tests passed for `format`, `cost`, `globe`, `filter`, and `latency` using Node's type-stripping mode.
- TypeScript/JSX syntax parse checks found no TS1xxx parse errors in the modified theme/admin files.
- Plugin inline JavaScript passed `node --check`.

## Not yet verified; do not deploy

- The environment has no Rust compiler/Cargo, so Hub `cargo fmt`, `cargo test`, Clippy, and release build are outstanding.
- Frontend dependency installation timed out and the npm cache lacks required packages; full Glyphscape and web-admin typecheck/Vite build are outstanding. The API test also requires React dependencies.
- No end-to-end HTTP test has yet exercised the Axum handlers with real session cookies and Bearer credentials.
- No production or staging server has been changed.

## Intended deployment order after all checks

1. Back up the live Hub SQLite database (including WAL-consistent backup), binary, and theme.
2. Deploy the Hub binary and let the additive schema migration run; verify API permissions and database version 16.
3. Deploy the built Glyphscape theme; verify anonymous/public and admin sessions separately.
4. Generate one Backup Token per node in the Hub admin node list.
5. Upgrade Bt-Safe-Backup to 0.1.3, configure HTTPS Hub URL + that node's token, then test one website and one database report.
6. Verify queue retry, duplicate report behavior, and that existing backup/FTPS/SHA-256/Telegram/Cron behavior remains intact.
