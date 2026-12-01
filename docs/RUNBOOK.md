# Operations runbook

Operational procedures reviewed for repository restructuring on November 13, 2026. Historical test observations below retain their original scope. **No public beta; no deployment authorization.** Complete the [launch checklist](archive/PRODUCTION_LAUNCH_CHECKLIST.md) before publication. Do not expose the development server. Local restructuring uses `chore/restructure`; the release branch remains unchanged. This runbook does not authorize a Git push, merge or deployment.

## 1. Release provenance and runtime

Use a reviewed local artifact and retain its manifest/hash and previous approved artifact. Create with `python scripts/ops/package_release.py --output /protected/new-release.tar.gz`; verify with `python scripts/ops/verify_release.py /protected/new-release.tar.gz --sha256 RECEIPT_HASH`. These commands never publish or execute the archive. The artifact excludes secrets, runtime SQLite stores, backup files and virtual environments. Store the receipt separately. Invoke packaged shell scripts with `bash`.

Runtime install: `python -m pip install -r requirements.lock`. QA: `npm ci`, install Playwright Chromium/WebKit, then the tests below. Docker uses a digest-pinned Python 3.12 image and non-root UID 10001 for the app and worker. Set `CADDY_IMAGE` to the reviewed custom Caddy image's immutable digest. Validate the chosen host before approval. Maintain a single application node because SQLite, feed caches and planner admission are local.

## 2. Prepare official timetables

`python scripts/gtfs/stage_gtfs.py --output /protected/NEW-candidate` downloads official MCTS GTFS over verified TLS, bounds extraction, builds and audits a separate candidate. `--zip /trusted/archive.zip` stages an already acquired archive. Never modify an active index or its matching CSVs in place. Review provenance, calendar coverage, `scripts/gtfs/audit_gtfs.py` results and real journey tests. Existing downloaded official files matched the active sources on November 9; no replacement was necessary. Coverage must be maintained beyond the current March 6, 2027 exception horizon, and checked per service date.

For manual building, export matching `GTFS_DIR` and a NEW `SCHEDULE_DB`, then `python -c 'from backend.services.transit_engine import Schedule; Schedule().build()'`. The build installs atomically only after success. Activate a reviewed matching CSV/index pair and restart to invalidate caches. Preserve the previous pair. Startup does not rebuild schedules. No public MCTS credentials were necessary for feeds verified in this workspace.

## 3. Secrets and full-release configuration

`.env.example` is a template, not an automatic dotenv loader. Use a host secret manager/protected environment file; never put secrets in Git, URLs, browser storage or command arguments. Private directories 0700, secret files 0600, volume ownership UID 10001.

| Setting | Required action |
| --- | --- |
| AYO_ENV | `production` |
| ALLOWED_HOSTS | Exact real hosts, no scheme; no wildcard |
| MODERATOR_TOKENS | Recommended. Nonempty JSON object of reviewer names and distinct production bearer tokens. Unset `MODERATOR_TOKEN` and `MODERATOR_NAME` when using this mode. |
| MODERATOR_TOKEN / MODERATOR_NAME | Shared-token alternative. Unset `MODERATOR_TOKENS`. The optional shared audit name defaults to `operator`. |
| PRIVACY_KEY | Separate stable random secret, at least 32 characters; keyed short-lived abuse identifiers |
| SUPPORT_EMAIL | Real staffed operator address; displayed in privacy contact |
| RETENTION_APPROVED | `1` only after policy/owner approval; required for full production |
| GTFS_DIR / SCHEDULE_DB | Matching approved official CSV directory and prepared read-only index |
| COMMUNITY_DB | Private persistent local SQLite path; preserve WAL/SHM permissions |
| VAPID_PRIVATE_KEY / VAPID_PUBLIC_KEY / VAPID_SUBJECT | Matching P-256 key file, public key and real `mailto:` operator contact |
| PUSH_ENCRYPTION_KEY | Fernet key protecting subscriptions and selected watch data |
| BACKUP_ENCRYPTION_KEY | Separate Fernet key; escrow independently from encrypted backups |
| BACKUP_RETENTION_DAYS | Reviewed 7–365 days, default 30 |
| PROXY_HOPS | `1` only behind exactly one trusted ingress replacing forwarded headers; otherwise `0` |
| PORT / BIND_HOST | Default 8000 / loopback; Compose binds within private network only |
| VEHICLES_URL / TRIP_UPDATES_URL / ALERTS_URL | Optional. Leave unset or supply the exact official HTTPS URLs in `.env.example`. Startup rejects empty values, relay addresses and other overrides in direct mode. |
| GEOAPIFY_API_KEY | Optional server-side key. A configured key enables address search after consent. Keep it in the protected app environment. |
| AYO_WALKING_ENABLED | Optional. Defaults to `0`. Set to `1` with a Geoapify key to enable consent-based walking directions. |
| AYO_PROVIDER_MODE | Compose sets `direct` in production. The separate local staging Compose file selects `staging-relays`. Leave `AYO_MCTS_RELAY`, `AYO_WALKING_RELAY` and `AYO_WALKING_KEY_FILE` unset in production. |

Generate push keys with `python scripts/ops/generate_push_keys.py --directory /protected/NEW-keys --contact REAL_EMAIL`; output is private files, not printed secrets. Import into secret manager. Generate the separate backup key using `cryptography.fernet.Fernet.generate_key()` into a protected secret file/manager without logging it. Retain old encryption keys for as long as corresponding backups need recovery. Changing push keys invalidates existing subscriptions; plan opt-in renewal rather than silently promising delivery.

`python scripts/ops/start_production.py` validates hosts, keys, retention approval, support contact, schedule and writable persistent storage before starting one Gunicorn worker/four threads. Full-release startup refuses missing configuration. Run exactly one `python scripts/ops/run_alerts.py` per store under supervision; it locks the store worker, records heartbeat and sends only qualified fresh predictions. App readiness requires its healthy heartbeat. Never run two senders for the same database. Browser/provider notification delivery is not guaranteed and must pass real-device acceptance.

## 4. Host, HTTPS and process preparation

`deploy/compose.yaml` prepares the app, sender and Caddy with persistent state/TLS volumes and read-only root filesystems. Select the approved host and set `AYO_RELEASE_ID`, `AYO_ENV_FILE`, `AYO_SECRET_DIR`, `CADDY_IMAGE`, `AYO_DOMAIN` and `TLS_EMAIL` in the Compose invocation environment. The VAPID file must already exist under the mounted secrets directory and be readable by UID 10001 with mode 0600. Start with a protected directory containing only the files required by the release. Domain/DNS, certificate account and ingress require operator provisioning. See [Production container controls](DEPLOYMENT.md#production-container-controls) for the network and storage layout.

Before first startup on the approved staging host: `docker compose -f deploy/compose.yaml config --quiet`, build the reviewed image, initialize the persistent volume ownership to UID 10001 using the host's approved storage procedure, and prepare `/app/instance/schedule.sqlite` with matching GTFS. A one-off container `python -c 'from backend.services.transit_engine import Schedule; Schedule().build()'` can build the initial index before app startup; set its environment/volume explicitly. Never create an empty index by starting the public app first. Keep candidate timetable activation and backups operator-controlled.

`bash deploy/release.sh` is a dry run. On an existing install, the approved
`--apply` path checks the running release ID and requires a verified encrypted
backup from the one-shot Compose job before replacing services. Set
`AYO_SOURCE_RELEASE_ID`, `AYO_BACKUP_HOST_DIR`, `AYO_BACKUP_KEY_FILE`, and
`AYO_BACKUP_KEY_ID` as described in [Deployment](DEPLOYMENT.md#local-encrypted-community-backups).
Use `--apply --first-install` only after confirming the state volume has no
existing community database. This mode also refuses existing app containers.
On health failure keep ingress closed and investigate.

Keep Gunicorn unpublished and limit access to its Docker networks to the services that need it. The current single-hop profile lets Caddy terminate TLS, ignores client-supplied forwarding headers at Caddy, and trusts only Caddy's sanitized client address and scheme in Flask. Verify the actual approved HTTPS host, HSTS, secure cookies, direct-backend rejection and spoofed forwarding resistance. Health/readiness allow local supervisor HTTP. Rider APIs require HTTPS in production. Configure privacy-preserving logs and ingress request size and time limits. Keep raw queries, GPS data, IPs, tokens, cookies and report bodies out of retained access logs. Health checks alone do not restart every unhealthy process.

## 5. Moderator operation and abuse

Configure exactly one mode. Use distinct names with 1–40 ASCII letters,
digits, underscores or hyphens. The audit name `system` is reserved for
automatic actions. Production tokens must be at least 32 printable ASCII
characters with no whitespace. Generate a separate high-entropy value per
reviewer, for example `openssl rand -hex 32`, using a protected terminal and
import the output directly into the secret manager. Keep tokens out of Git,
shell history, URLs, transcripts, and shared logs.

Production refuses startup if credentials are missing, blank, use known
placeholders, or contain malformed, duplicate or conflicting settings. Remove
unused variables entirely. An empty variable is an invalid configuration.
Startup errors do not include credential values or reviewer names. Invalid
request credentials receive a generic unauthorized response.

Use `python scripts/ops/moderate.py --url https://APP_HOST queue --state pending`. Token is prompted, or injected via protected `AYO_ADMIN_TOKEN`; never an argument. Additional commands: `queue --state held`, `queue --state flagged`, `queue --after LAST_ID`, `summary`, `audit`, and `review REPORT_ID approved --reason reviewed` / `review REPORT_ID rejected --reason spam`. Reasons also include personal_info, unsafe, incorrect, other and resolved. TLS is required; loopback HTTP requires explicit `--allow-local-http` for isolated QA only.

Named reviewers review text, reject personal information, threats, spam and misleading content, and escalate urgent abuse according to the staffed policy. Three distinct daily peer flags hide a report for review, not proof of abuse. Daily HMAC/cookie limits are deterrents, not verified identities; monitor evasion and shared-IP effects. Pending, held, rejected and expired reports never appear publicly. Approval cannot extend 24-hour expiry. Review actions record actor, reason and time. Review held/flagged queues and oldest-pending age at the assigned cadence.

To rotate a named token, update that reviewer's value in the protected map
while retaining the audit name. To revoke access, remove the reviewer and
ensure at least one valid reviewer remains. For a shared token, coordinate
replacement with every authorized holder. Recreate the app container to load
updated environment values, then verify over the approved HTTPS origin that
the replacement can read the queue, the former token and an unauthenticated
request receive HTTP 401, and an authorized action on an isolated fixture
records the expected reviewer. Keep audit evidence protected. Shared-token
actions identify the configured shared name, so use named tokens for individual
attribution.

Public report listings and reliability views use the earlier of the stored
expiry and 24 hours after submission. At that timestamp the report is no longer
public or eligible for votes or flags. Nearby counts use the same rule. The
public cutoff does not change stored expiry, access to operator review
records, or the maintenance schedule. Report IDs are positive decimal integers
through SQLite's signed 64-bit maximum. The moderation `after` cursor accepts
the same range plus zero. Invalid authenticated requests for IDs or cursors
receive HTTP 400, as do invalid IDs sent to the public vote and flag routes.

## 6. Backups, retention and recovery

Use `bash deploy/backup-community.sh` for active, idle or stopped Compose
state. Its short-lived SQLite coordinator makes the sidecars available without
opening ingress or starting the app or worker. See the dedicated workflow in
[Deployment](DEPLOYMENT.md#local-encrypted-community-backups). The legacy
`community_storage.py --backup` path is available only outside production.
The supplied Linux timer uses the dedicated command every 30 minutes.
Review settings and host prerequisites in
[Scheduled backups](DEPLOYMENT.md#scheduled-backups-and-off-server-preparation).

The existing retention command, when explicitly approved and enabled, removes
reports more than seven days past their **stored** expiry, orphaned votes and
flags, expired watches and delivery state, and audit entries older than 30 days.
Public visibility ends earlier at the effective 24-hour cutoff. Encrypted
archives can retain expired data until archive expiry. The independent daily
`ayo-physical-retention.timer` runs only when the app store is available and
`RETENTION_APPROVED=1` is explicitly configured. Investigate physical retention
failures in that service's own journal. After correcting a lock or app outage,
rerun the purge-only service. Backup status and archive rotation are separate.

- `python scripts/ops/backup_policy.py retain` previews archive rotation.
  Apply runs only after a new verified recovery point. Keep snapshots aged
  at most 48 hours. After that, keep the newest verified snapshot per UTC day
  through the exact seven-day boundary, including pre-release snapshots.
  The newest verified recovery point is retained regardless of age. Beyond
  seven days this is a privacy-retention exception. Notify the operator and
  reconcile the exception against the privacy policy. Record an explicit
  decision and review deadline within 24 hours in the incident record. When
  exceptional retention is approved, persist the decision reference with
  `backup_policy.py ack-retention --digest SHA256 --decision-ref INCIDENT
  --review-by UTC_ISO_TIMESTAMP`. Use the full digest from the authorized
  private archive. The status reports overdue duration, whether a newer point
  exists, and the operator action. Acknowledging the exception does not clear
  the alert status or delete archives. Review it by the deadline and replace
  the stale recovery point as soon as a safe backup is available. The status
  summarizes up to 48 archives and exposes a total count. Use the dry run for
  the full inventory. Operator journal alerts and JSON are local signals for
  Step 3. They do not page a recipient yet.
- Select archives by authenticated UTC capture time. A malformed managed
  archive, unavailable retired key, future timestamp or backward clock
  movement blocks rotation. A gap greater than one day places rotation on
  hold until an operator checks the clock and runs `run --ack-clock`.
  Unknown files and symlinks are not removed.
- `python scripts/ops/backup_policy.py status` emits operator JSON. It warns
  when the newest verified off-server capture reaches 45 minutes and reports
  a breach at 60 minutes. A local success never advances that clock.
  Missing or invalid evidence is unknown and returns a nonzero status.
  Track local capture and completion, remote verification, duration, failures,
  retention outcome, disk headroom and the 24 MiB database growth warning.
- Escrow backup keys independently from both host and bucket. Require
  restricted access and tested retrieval on an isolated replacement host.
  Rotate by switching the active file and adding its former key to the
  private keyring under its existing ID. Record which archive IDs and
  recovery points reference each key. Keep retired keys until every
  associated retained or emergency archive has expired or been disposed of.
  Test recovery with the old key before retirement.
- With the separate restore identity, use `backup_policy.py retrieve
  --digest DIGEST --bytes SIZE --destination /private/retrieved.enc`.
  Verify from a trusted receipt, then run the existing authenticated
  restore command in new isolated storage. Keep provider lifecycle,
  key escrow and receipt recovery in the replacement-host drill.

### Isolated disaster recovery

1. Close ingress and disable external delivery and providers before starting
   recovery services. Preserve the failed database, its sidecars, and the
   encrypted archive independently. Verify the release artifact and its
   receipt. Retrieve the archive and key from separate protected locations.
2. Run the restore command under the database identity (UID/GID 10001 in
   Compose) in separate private storage. The destination's containing
   directory must not already exist. Do not point any active service at it.

   ```bash
   python scripts/ops/restore_backup.py --source /protected/retrieved.enc \
     --destination /isolated/new-point/community.sqlite \
     --key-file /protected/backup.key --release "$AYO_SOURCE_RELEASE_ID"
   ```

   Version 1 must match the authenticated release ID exactly. Legacy archives
   have no authenticated release ID. Confirm provenance from independent
   operator records before adding `--allow-legacy`. Legacy input still passes
   SQLite integrity, schema and relationship checks. The legacy
   `BACKUP_ENCRYPTION_KEY` input remains supported. Keep restore output and
   temporary plaintext on access-restricted encrypted storage. TERM, INT and
   HUP are recorded without interrupting cleanup. Cancellation before
   publication removes the attempted output. Cancellation after publication
   preserves the verified database, removes its temporary hard-link name and
   returns a signal-specific nonzero status. Wait for cleanup before retrying
   and use a new isolated path.

   After SIGKILL, host failure, or a filesystem error, quarantine and inspect
   the private directory. A stalled filesystem call can delay cleanup. An error
   after publication can leave a complete file whose durability still needs
   verification. Unlinking a file does not guarantee forensic erasure on an
   SSD, journal, filesystem snapshot, or copy-on-write storage.
3. Reconcile any moderation and deletion actions since the recovery point
   while ingress stays closed. Preserve pending and rejected state. Review
   maintenance in dry-run mode against the isolated database and apply only
   the existing approved retention procedure before any authorized cutover.
   Public report readers use original timestamps and the effective 24-hour
   cutoff. Physical report purge and 30-day audit retention are separate.
4. Recovery clears Push watches, deliveries and worker heartbeat together.
   Riders with active watches may need to subscribe again. Keep Push delivery
   blocked until validation is complete and exactly one worker has recorded a
   fresh heartbeat. Recent rate counters remain but may undercount requests
   since capture. Keep abuse controls conservative when reopening ingress.
   The restored Geoapify, walking and tile counters are set at least to their
   caps for the current UTC day. If cutover moves to a later UTC day, verify
   actual usage or hold those calls until that day's reset. Keep other metered
   providers disabled until their usage is known or the provider reset passes.
5. Rebuild the timetable from the exact bundled GTFS files for the selected
   release. Compare with a verified reference index or an independent
   rebuild. Review integrity, coverage, input hashes, logical digest, row
   counts and space consumption.

   ```bash
   python scripts/ops/verify_schedule_recovery.py \
     --gtfs data/google_transit --directory /isolated/new-index
   ```

6. Start the app privately against the recovered community and schedule
   files. Check health, then require a fresh heartbeat and readiness from
   exactly one worker. Test nearby stops, scheduled arrivals, routing,
   moderation and expired report exclusion. Simulate worker and app failure.
   Preserve the original volume until incident review. Only explicit operator
   authorization permits changing production mounts or reopening traffic.

The network-disabled Docker drill entry point is `tests/ops/recovery_drill.py`.
Use the verified AYO image as UID 10001, two new empty private volumes
mounted at `/original` and `/recovery`, and pass the source release ID.
Run while the bundled timetable covers the current date and upcoming service
so the scheduled-arrival and journey assertions have valid samples.

For corrupt or incomplete archives, retry an older verified recovery point
and document the lost interval before proceeding. For a mismatched schema or
release, recover against the verified matching artifact. For missing keys, use
escrow or select another recoverable archive. For insufficient space, use
separate approved storage before retrying. Time the whole recovery on a clean
candidate host and demonstrate off-server retrieval before claiming the
one-hour RPO or 60-minute RTO.

## 7. Monitoring and capacity

- `/api/health`: liveness/version/source revision. `/api/ready`: local storage, prepared schedule, active service today and sender heartbeat; 503 is a deployment gate. Realtime freshness is monitored separately.
- Run `python scripts/ops/monitor.py --help` for the read-only monitor. Wire real external recipients for availability, upstream ages, worker failures, expired GTFS, disk/WAL growth, backup age, TLS renewal and moderation queue age. A CLI output is not an external on-call service.
- API per-peer budgets: 120 reads/minute, 12 writes/minute, 8 planner/minute; 3 reports/hour, 30 votes/hour, 4 abuse flags/hour, 6 push subscriptions/hour. Account for shared IPs. Two expensive planner searches admitted; excess receives 503/Retry-After. Successful short-lived cache is bounded and never extends itinerary validity.
- Feeds have verified TLS, no redirects, size cap and total request deadline; unavailable sources stay unavailable/scheduled-only. Sender has bounded rounds, retry/deduplication and privacy-safe count/error-type logging. Never treat missing service alerts as proof of normal service.
- Small local concurrency results are recorded in archive/qa/full-release-performance.json; establish sustained target load on selected host. Do not replicate SQLite across independently writable nodes.

## 8. Tests and acceptance

Run `python -m unittest discover -s tests -t . -q` and `npm test`. With a loopback app and Playwright browsers installed, run `npm run test:browser`, `npm run test:features`, `npm run test:release`, `npm run test:live`, `npm run test:a11y`. See test files for AYO_TEST_URL/AYO_CHROME_PATH and report-path options. Set up isolated community storage/secrets for production-profile tests; never seed synthetic reports into rider storage. Audit Python lock/npm dependencies and final image, syntax-check scripts, verify artifact and collect CI receipts. Existing local evidence is documented in archive/LAUNCH_READINESS.md; remote CI/container and actual device acceptance remain outstanding.

Physical-device acceptance must include real speech output, location denial, native EN/ES push with page closed and qualifying real prediction, installation, offline/reopen/update, VoiceOver/TalkBack and Spanish review. Automated mocks are not substitutes. Complete the full checklist, request explicit deployment approval, then execute on approved infrastructure.

## 9. Rollback and incident recovery

1. Close ingress/maintenance mode and drain traffic. Record artifact/index IDs and incident reason without rider content.
2. Take a NEW encrypted online backup. Preserve failing artifact and existing state; do not reset databases.
3. Select previous approved image and matching timetable. Confirm schema compatibility. `bash deploy/rollback.sh` is a dry run; approved compatible rollback requires `--apply --schema-compatible`, previous `AYO_RELEASE_ID`, matching protected environment and `AYO_BACKUP_DIR`. It does not build or pull an unreviewed replacement.
4. If schema is incompatible, restore the matching encrypted backup into a NEW path, explicitly assess lost reports/watches since that snapshot and update mounts under approved change control. Never blindly overwrite the latest database. Push-provider effects cannot be undone by restoring SQLite.
5. Require healthy app/sender, active calendar, real named-stop journey, private unapproved report and monitoring before reopening traffic. Keep previous versions until incident review and approved retention.

Encrypted backup/new-path restore, graceful Gunicorn restart and local TLS were exercised in isolated storage. Actual host/container rollback, off-host recovery and public certificate renewal remain required rehearsals, not completed claims.

## Integrated routing audit follow-up (baseline 548fdde)

The planner now retains up to four incoming-trip labels per stop; uses verified scheduled times with an AYO generalized score (arrival plus five minutes per transfer, half walking time and 0.3 seconds per meter of endpoint backtracking); and excludes gross short-trip detours. For stop pairs within 800 m straight-line, stop-sequence segment distance above max(1,200 m, four times direct distance) is excluded. Same-route opposite-direction transfers that return within 150 m of earlier boarding after an initial ride over 800 m are excluded. These are disclosed quality policies, not statements that no other service exists. The search remains bounded: two rides, 100 departures per boarding search, eight-hour departure horizon and eight-second search budget. No-route results retain official-planner and explicit nearby-platform alternatives. Never silently substitute a stop or infer safe crossings.

Optional estimated walking is off by default. With opt-in, the engine can estimate walks up to 400 m between official stops at 1.1 m/s, with a two-minute minimum. Travel between an external GPS or address location and the selected stop is outside the itinerary. A walking-only result uses `data_type: estimated_walk` and an estimated timing label. Bus shapes are clipped using compatible GTFS source distances, with a labeled full-trip fallback.

The current Trip Planner supports Leave Now, Depart At and Tomorrow. Tomorrow uses Milwaukee's next calendar date and starts at an editable 9:00 a.m. Ambiguous and nonexistent Milwaukee wall times are rejected. The API rejects Arrive By and conflicting time parameters. Installed GTFS dates determine the coverage window, and after-midnight service can carry the prior service date. The result expires at the earlier of its latest feasible start and five minutes after the request.

Local targeted checks use `npm run test:routing` for actual Cass/Jackson platform selection and opt-in walking in WebKit/Chromium. The suite honors rate limits and can wait until the next minute. Set `AYO_TEST_URL` to the running test instance. Optionally set `AYO_CHROME_PATH` to use installed Chrome. The real-schedule check needs current service coverage. GitHub Actions runs the deterministic Linux suite against the pushed revision, prepares the bundled GTFS index, and uses a consistent loopback server URL.

## Six feature workspaces and paid voice boundary

The workspace release is documented in archive/FEATURE_WORKSPACES_RELEASE.md. One Leaflet map and the existing planner are moved and restored inside an accessible dialog. The current v37 shell includes application scripts under /static/js/. Public discovery endpoints include `/api/explore/stops` (explicit radii, 50-item pages with total and next cursor), `/api/explore/stops/ID` and `/api/explore/routes`. `/api/agent/tools` accepts seven allowlisted rider tools. The planner can use consented address search when Geoapify is configured, then requires selection of an official stop. The rider can select among up to three bounded-search candidates. Preserve the existing transfer and detour policies.

OpenAI Realtime WebRTC uses a server-mediated SDP boundary at `/api/agent/session`; the private API key never leaves the backend. This was tested with mocked provider responses only. Default `AYO_REALTIME_ENABLED=0` and `AYO_VOICE_SPEND_APPROVED=0`. Do not enable these merely because a key exists. Live paid voice additionally requires a trusted server `app.config['AYO_VOICE_AUTHENTICATE']` callable returning an authenticated account identity, a valid OpenAI account/model/billing setup, provider-level spending restrictions, server-side session supervision and actual device/provider acceptance. Never derive identity from an untrusted user-supplied header. No authentication account service is provisioned here.

Admission is persisted per UTC day: at most 20 global starts and three per authenticated account; failed starts conservatively consume admission. One provider setup request at a time, bounded network timeout and max_output_tokens 256 protect local capacity. The browser stops local capture after 180 seconds, close/hide/offline/disconnection; this client timer is NOT a tamper-proof financial/session cap. Provision and validate a server-controlled lease/termination policy before public paid use. Keep these flags disabled until those controls and billing limits are approved. Provider credentials belong only in the secret manager. `AYO_REALTIME_MODEL` defaults to the documented gpt-realtime-2.1; confirm account availability before enabling.

No audio/transcripts are stored by this application server; provider retention/processing terms require separate review. Only explicit selected transit IDs are supplied as conversation context. Language changes may use one-use tab session storage for those IDs, revalidate them and remove that storage entry after reload. Native voice, speech output, background push, installation, screen readers and browser zoom still require physical owner acceptance. QA's supplied predictions and mocked audio/provider responses never enter runtime code or rider data.

QA additions: `npm run test:workspaces`, `test:workspace-failures`, `test:weather`, `test:controls`, plus `test:workspaces-live` for actual current feeds/schedules. Set one `AYO_TEST_URL` for every suite; install pinned npm dev tools and Playwright Chromium/WebKit on the chosen Linux runner. CI configuration is prepared, not remotely executed without an approved push. Generate and verify a new source artifact after any approved source change; do not reuse an older receipt.


## Location privacy acceptance

On the approved HTTPS origin, check the English and Spanish disclosures on
physical devices. Use synthetic or public locations. Exercise a fresh GPS
permission prompt, a return to Home with permission granted, and manual
selection after denial. Confirm Google Maps and Apple Maps receive the
disclosed endpoints only after activation, including the native Apple Maps
handoff on supported devices. Confirm Geoapify requests follow explicit
consent and that browser weather requests carry rounded coordinates.

Upgrade an installed app from v36 to v37, confirm the updated offline notice
in both languages, and verify saved stops, routes and journeys survive.
Review hosting, ingress, application and error logs for precise coordinates,
address queries and provider credentials using synthetic markers. Verify the
deployed community retention schedule separately from the public expiry test.

### SQLite cleanup and production verification

The moderator startup fixture and the Geoapify budget fixture now explicitly
close their SQLite connections after the transaction context exits. Full
unittest discovery with resource warnings enabled no longer reproduces the
fixture warning.

**Step 1G verification.** The community database opener now rolls back and
closes its connection on failure before returning it to the caller. A
temporary incompatible schema reproduced the former failure and was used for
five regression attempts with automatic garbage collection disabled. The test
verified immediate access by a separate writer and preserved the original
table and row. A separate pre-transaction error preserved the original
exception and confirmed the connection was closed. Review the candidate
checks and remaining gates in [Release readiness](RELEASE_READINESS.md).

On the selected host, verify the retention scheduler and backup policy using
an isolated store containing a legacy report with a later stored expiry.
Confirm the report disappears publicly at the effective cutoff and the
retention dry run uses the stored expiry. Verify final ingress host rejection
and TLS on the approved production origin.

## Repository paths and local device testing

Application services are in `backend/services/`; launchers remain `app:app` and
`backend.app`. Bundled GTFS is now `data/google_transit/`; the default schedule and
community stores remain `instance/schedule.sqlite` and `instance/community.sqlite`.
Existing custom absolute `GTFS_DIR`, `SCHEDULE_DB` and `COMMUNITY_DB` settings remain
supported. Operator environments explicitly naming the old bundled `google_transit`
path must be updated to the new data directory before deploying this checkout.
Do not move or rebuild an active database as part of updating a source path.

Local desktop command: `.venv/bin/python scripts/dev/dev_server.py --port 5001`.
It has no interactive debugger or automatic reloader. Restart an identified local
process after Python changes; compare `/api/health` with the expected source
revision to avoid a stale backend serving new static assets.

See [iPhone testing](IPHONE_TESTING.md) for private HTTPS, CA trust, GPS and native
Voice acceptance. The prepared certificate's IP/expiry must match the actual
network/device test. Trust installation and LAN exposure remain owner actions.
HTTP and HTTPS have separate browser storage origins; retain existing favorites
and use the guide's optional owner-controlled transfer rather than clearing data.

The migration preserves old static asset URLs through an explicit alias map,
keeps `/static/privacy.html` as a template response and retains service-worker
scope `/`. Test old-shell-to-current-worker upgrade and offline navigation with
`npm run test:pwa-upgrade`. APIs are never cached as current transit data.
Historical test reports are in `docs/archive/`; current restructuring results and
coverage limits are in [the restructuring report](archive/PHASE_B_ORGANIZATION.md).
