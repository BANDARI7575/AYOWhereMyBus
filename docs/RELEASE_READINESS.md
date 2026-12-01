# Release readiness

## Step 1G security audit — November 30, 2026

Reviewed baseline: `41ceb83664395300dd5ac587817df9fb923ba5cc` on
`chore/restructure`, plus the local SQLite initialization cleanup below.
The historical November 22 review follows this section.

### Decisions

| Scope | Decision |
| --- | --- |
| A. Local security remediation | The SQLite cleanup and locally testable controls passed the checks below. Residual findings are recorded for review. |
| B. Database backup and recovery preparation | Ready for operator review and separate approval to start the next milestone. |
| C. Public production launch | **Blocked.** Hosting and authenticated ingress, native artifact verification, backup/recovery, monitoring and High-severity risk disposition are still required. |

### November 30 finding reconciliation

The ten rows retain the original audit severities. Remediation references
below were verified as ancestors of the reviewed candidate.

| # | Original severity | Original finding | Status and evidence |
| --- | --- | --- | --- |
| 1 | CRITICAL | Intended release had no committed, CI-verified artifact. | **Resolved for the Step 1A baseline.** The Trip Planner changes were committed and verified in CI at `748c6e747f9b3f5e74cad4ab781f2005ce4a3552`. This candidate requires its own exact-SHA CI check. |
| 2 | HIGH | Staging images contained OS packages with available security fixes. | **Resolved for the targeted packages.** Step 1B pinned the fixes at `70510fe6b7228b41af03749eda063910de9b5951`. Fresh candidate scans still show 15 unique High CVEs, tracked separately for launch disposition. |
| 3 | HIGH | Production proxy chain was unverified. | **Open.** Step 1C at `44eeef35d4b679ff3683e08f412e895a183ac881` verified forwarded-header handling for local direct ingress. The actual public proxy chain and origin isolation remain unverified. |
| 4 | HIGH | Production Compose had weaker proxy isolation and different relay wiring than staging. | **Mitigated locally.** Step 1C at `44eeef35d4b679ff3683e08f412e895a183ac881` hardened the containers, isolated Gunicorn and required direct provider configuration. Verify the effective topology and provider egress on the selected host. |
| 5 | HIGH | Named moderator credentials could pass startup without a usable moderator. | **Resolved locally.** Step 1D at `baf288430a55eb51c26451806cc4afb1020b08c6` unified startup and request checks, including conflicting modes and placeholders. The Step 1D starting tree already rejected the empty map. Both supported modes and audit attribution passed tests. |
| 6 | HIGH | Trip Planner could disclose precise origins without matching advance privacy disclosure. | **Resolved locally.** Step 1E at `54af723c026d84aba45cd3b193e768794a16ff4c` added bilingual advance disclosure for GPS and address coordinates. Chrome and WebKit verified the disclosure and activation flows. Native device handoff remains a launch check. |
| 7 | MEDIUM | The 24-hour report cap was inconsistent across public readers. | **Resolved locally.** Step 1F at `41ceb83664395300dd5ac587817df9fb923ba5cc` applied the effective cutoff to public readers and report interactions. Physical database deletion follows separate retention and maintenance rules. |
| 8 | MEDIUM | Resource limits left a shared SQLite database bottleneck. | **Open.** Scoped indexed report reads and bounded inputs reduce request work. Step 1G releases an initialization lock on failure. Normal writes, including rate-limit accounting, still share SQLite's single writer. Candidate-host load testing remains required. |
| 9 | MEDIUM | Some integer inputs lacked range validation before SQLite binding. | **Resolved locally.** Step 1F at `41ceb83664395300dd5ac587817df9fb923ba5cc` bounds IDs and cursors before binding and tests controlled HTTP 400 responses. |
| 10 | LOW | Unmatched staging hostnames returned an empty HTTP 200 at Caddy. | **Resolved in staging.** Step 1F at `41ceb83664395300dd5ac587817df9fb923ba5cc` returns 421 for unmatched hosts. Trusted local HTTPS verified the fallback and approved host access. Production host rejection remains a separate gate. |

### New or carried-forward findings

- **RESOLVED locally — SQLite initialization failure cleanup.** Step 1F
  reproduced a retained write lock after a failed schema setup. The local
  Step 1G patch rolls back and closes before re-raising the original error.
  Five successive incompatible-schema attempts with automatic garbage
  collection disabled released the lock and left the original table and row
  intact. A permission error before the transaction also closed the connection.
  Healthy WAL, foreign keys, success commits and exception rollback passed.
- **OPEN — database exception text in protected logs (Medium local assessment).**
  A synthetic SQLite failure produced a generic 503 and no CORS grant. The
  server logging call still receives the exception object and formats its
  details. Restrict log access and review type-only database error logging and
  synthetic marker tests before public launch.
- **DEFERRED TO PRODUCTION VERIFICATION — production unmatched Host response
  (Low local assessment).** The direct Gunicorn request is unpublished and
  Flask rejects the unknown Host. The current production proxy returned an
  empty 200 for an unknown Host over otherwise valid TLS. Verify explicit
  rejection at the selected real ingress and re-check origin reachability.
- **OPEN — local hostname in operator documentation (Low local assessment).**
  Existing local staging instructions contain a workstation hostname.
  Treat it as operational metadata and review redaction before publishing
  repository documentation outside the operator audience.

### Repository, secret and application checks

Gitleaks 8.30.1 was downloaded from the official release and verified against
the published SHA-256 checksum. Its full-history diff search scanned 74
reachable commits with patch content, and scans of the tracked working-tree
copy and the existing ignored source ZIP found zero signatures. The reachable
history path review found only an environment example among dotenv, database,
and key-file candidates. The current tracked tree and ZIP inventory contained
no database or private-key paths. Trivy reported no secret matches in the four
candidate images. Candidate Compose used synthetic credentials, and existing
volumes and operator secrets were left untouched. These scanners cover known
signatures and inspected artifacts. They cannot prove the absence of secrets,
private data, or undiscovered files outside those inputs.

The backend suite covers bound queries, report input validation, cross-origin
writes, body and request budgets, moderator and audit authorization, error
redaction, fixed provider endpoints, HTTPS/no redirects and push destination
validation. Browser regressions cover bilingual text, safe report rendering,
location consent and rounding, storage, and offline cache boundaries.
Production-profile HTTPS checks exercised redirect and security headers,
spoofed forwarding, direct socket isolation, provider startup refusal and
readiness. Provider clients are bounded, and direct MCTS uses approved HTTPS
endpoints. Host egress controls and the real ingress still require verification.

### Executed checks

| Check | Result |
| --- | --- |
| Full pytest | 181 passed, 153 subtests passed |
| Full unittest with ResourceWarning enabled | 174 passed on macOS and 174 passed in each rebuilt Linux image, ARM64 and emulated AMD64. No resource warning reported. |
| Frontend units | 44 passed |
| Browser regression | 26 suites passed on the isolated loopback fixture. These include the Chrome and WebKit live MCTS journey and workspace suites and the Chromium-only deterministic journey fixture. The browser suites used local HTTP. Separate staging and production HTTPS checks used their respective local CA roots. |
| Local production-profile hardening | UID 10001 and zero capabilities on app and worker, read-only roots, no-new-privileges, bounded scratch mounts and protected persistence. Only Caddy published loopback ports. Caddy's only effective capability was NET_BIND_SERVICE and its admin port was closed. |
| Startup, shutdown and integrity | All three services stopped cleanly and returned healthy after restart. Worker loss produced readiness 503. Both SQLite stores passed quick_check. Fixture data, volume identities and CA fingerprint survived. |
| Verified HTTPS and providers | Staging hostname, Wi-Fi restrictions and production TLS/security checks passed. Production accepted fresh official MCTS vehicle, trip and alert data, and the official GTFS journey succeeded. One consented Geoapify walking request used a public landmark and the authorized routing-only credential. Open-Meteo returned a live reading for approximate public coordinates. |
| Image and dependency checks | All four pinned builds and artifact scans passed. The Caddyfile validated in both images. See [candidate scan and advisory disposition](DEPLOYMENT.md#step-1g-candidate-scan). |

Local staging validation reported existing forwarded-header and formatting
warnings. Live production address geocoding and native device flows are
covered by the launch gates below.

### Launch gates

Public launch remains blocked until the following checks are completed and their
results recorded. No issue found in Step 1G blocks separately approved local
backup and recovery preparation.

- Record a disposition for each remaining Debian and Caddy vulnerability. Build
  and rescan the exact native deployable images with current advisory data.
  [Container scan and risk register](DEPLOYMENT.md#step-1g-candidate-scan)
- Verify production unknown-host rejection over the selected ingress.
- Verify trusted proxy sources and forwarded headers, firewall rules, and public
  origin isolation on the selected hosting topology.
- Review sensitive exception logging and verify that application and hosting logs
  redact sensitive inputs and restrict access.
- Load-test the candidate host with concurrent readers and writers. Measure
  SQLite contention, latency, 429/503 responses and service readiness.
- Verify native-host startup, worker readiness, restart and persistence.
- Verify encrypted backups and restore into separate storage, then check the
  restored data and application behavior.
- Configure and test monitoring and operational alerting.
- Verify community moderation and execution of scheduled retention and cleanup.
- Verify privacy disclosures, installed service-worker upgrades, native Maps
  handoff and Web Push on physical devices.
- Verify consented live address geocoding in production.
- Verify production DNS, public TLS issuance and certificate renewal.

## Historical release-readiness review — November 22, 2026

Assessment of the existing `chore/restructure` branch at committed baseline
`ee7efbc036c04b479d1bb1601ecf3e5ce642ec42`, with the local changes described below.
The review uses installed Chrome and Playwright WebKit on macOS, Python 3.14.8
and Node 24.11.0. It does not authorize publishing or deployment.

## Defects and targeted corrections

1. **Routing test state:** the direct-bus test inherited enabled walking, then
   asserted that its first leg must be a bus. The real planner correctly returned
   a faster estimated walk. The test now explicitly disables walking for the
   bus-service assertion, then explicitly enables it for separate walking
   coverage. Original status, exact-stop, bus-leg, geometry, ordering and
   accessibility assertions remain. A new isolated backend regression proves a
   faster short walk wins over an available direct bus and is labeled estimated,
   with no pedestrian geometry. The routing algorithm was not changed.
2. **Trip contrast in light mode:** Trip retained its approved charcoal surface
   but inherited light-theme foreground variables. This made fields, notes,
   inactive controls and the submit label fail contrast checks. Trip now scopes
   the existing dark palette to its own surface, including text and native input
   color scheme. No layout, functionality or other screen was redesigned.
3. **Failure-recovery test cache:** a test opened retired cache `ayo-shell-v28`,
   creating an empty cache and failing the asset assertion. It now reads the
   expected cache name from the shipped worker. Asset presence, API exclusion,
   offline reload, stale prediction/feed suppression and deduplication assertions
   remain unchanged.
4. **Documentation:** removed a duplicate README introduction, repaired two
   missing restructuring-report links, and corrected current navigation,
   walking-setting and worker-version descriptions. Historical reports remain
   retained and are not current acceptance certificates.

## Test scope

The executed commands cover Node units, full Python discovery, core browser
configurations, release/features, routing, accessibility, Trip controls, Trip,
journey fixtures, weather, SVG, scroll restoration, display units, map layout,
failure recovery, PWA upgrade, Home/chat, Alerts, Saved, Founder, unmocked live
journeys, live workspace handoffs and the standalone accessibility audit.

Aliases such as `test:map`, `test:controls`, `test:utility`, `test:workspaces`,
`test:home`, `test:completion` and `test:utility-pwa` invoke scripts already covered
by these commands; they are not counted as additional independent test suites.
Tests use isolated browser contexts. The local QA server uses a separate community
SQLite file and port 5056; the existing server on 5055 was not replaced.
Final QA health reports `ok`, source revision `5d00bc57ea2c` matches the final
application bytes, and delivered Trip CSS matches disk. Installed
browser dependencies were used; no packages were installed or upgraded.

The following completed results are verified:

| Check | Result |
| --- | --- |
| `npm test` | 38 passed |
| Full Python discovery | 133 passed, including the new ranking regression |
| Frontend/test JavaScript syntax | 56 files parsed successfully |
| `test:browser` | 12 configurations passed |
| `test:release`, including final rerun after the contrast fix | 36 configuration/result lines passed |
| `test:a11y`, final rerun | 12 configurations passed across screens, themes, languages and both engines |
| `test:features` | Both engines passed |
| `test:trip-controls` | Four configurations passed |
| `test:trip` | 16 configurations passed |
| `test:routing`, corrected test | Four real-GTFS configurations passed; rendered-journey accessibility checks passed |
| `test:journey-fixtures` | Three responsive viewports; suite reports 62 assertions/scenarios, including Spanish/map fallback |
| `test:weather` | 12 checks passed |
| `test:svg`, `test:scroll`, `test:units-browser`, `test:map-layout` | Passed |
| `test:failure-recovery`, final rerun | Both scripts passed in Chrome and WebKit |
| `test:pwa-upgrade` | Both engines passed; favorites retained |
| `test:chat`, `test:alerts-visual`, `test:saved`, `test:founder` | 16 configurations passed per suite |
| `test:live` | Six unmocked GTFS browser journeys passed |
| `test:workspaces-live`, isolated rerun after the minute reset | Chrome desktop and WebKit mobile passed real stop/favorite/planner/tracking handoffs |
| Standalone accessibility audit | 12 language/viewport/theme scans, no reported violations |
| Imported GTFS integrity audit | Passed all configured integrity checks |
| `pip check` | No broken requirements; installed runtime packages match all 30 lockfile pins |
| npm advisory audit | Zero reported vulnerabilities |
| OSV query of 30 pinned Python packages | Zero advisory matches |

Initial failures are retained in the local logs rather than erased: the original
routing assumption, light-mode Trip contrast and old-cache test each failed
before correction. Their final reruns passed. The first live workspace run also
encountered HTTP 429 after back-to-back live suites shared the same eight-search
minute budget. This is expected enforcement; no production rate limit was relaxed.
The standalone rerun waited for the next minute, required HTTP 200, and passed
both engines. No configured suite remains failed or blocked after these reruns.

Automated checks are not a complete human accessibility audit. Most interaction
suites use explicit fixture/provider responses. Those results do not certify
current external data, GPS permissions or provider delivery. Separate unmocked
checks below establish the observed live/API behavior.

## Transit behavior verified

- Leave Now selects the current-time mode, clears/disables the future input,
  gives confirmation and does not submit a search. Find My Journey sends no
  future override; backend tests verify America/Chicago request-time handling
  and separate cache entries from future searches. The short-lived journey
  cache also separates Milwaukee service windows at timetable boundaries.
- Depart At converts the selected Milwaukee wall time to an explicit instant;
  invalid, past, ambiguous/nonexistent DST and unsupported windows are rejected.
  Tomorrow opens at an editable 9:00 a.m. on Milwaukee's next calendar date.
  Swap exchanges selected IDs and their displayed locations, preserving time.
- **Arrive By remains unsupported.** Its visible explanation and official-planner
  fallback are tested. The API rejects Arrive By and conflicting time parameters.
- The installed GTFS calendar determines coverage. An uncovered search window
  has a distinct response from a covered search with no connection. Overnight
  trips can still use the preceding published service date.
- Results expire at the earlier of five minutes after the request and the latest
  feasible start, accounting for the walk to boarding and checking transfer
  minimums. An itinerary that has already missed that cutoff is rejected.
- Search is bounded to two bus rides, four incoming labels per stop and an
  eight-hour horizon with an eight-second computation budget. Ranking includes
  transfer, walking and backtracking penalties. It is not a globally optimal
  router, but a fast legitimate walk is not forcibly replaced by a bus.
- Walking connections are off by default. Riders can opt in to straight-line
  estimates. Walking legs contain `estimated: true` and empty geometry. The
  estimates do not verify crossings, accessibility, or pedestrian routes.
  External map links remain available.
- Official-data direct-bus checks observed Route 14 between Stops 2783 and 9651
  with walking disabled. Separate walking-enabled cases retained their estimate
  labels and no invented geometry.
- A read-only current-time GTFS probe found a two-bus journey from Stop 2783
  (WISCONSIN & CASS) to Stop 4231 (HIGHLAND & N35), using Routes 14 and 30 via
  Stop 9651. Its 1,140-second transfer margin exceeded the 180-second minimum.
  This is a dated schedule observation, not a promise of future service or a
  live arrival prediction. Fixture tests additionally cover forbidden/minimum
  transfers, incoming-trip restrictions, extended service days and DST.
- Six actual GTFS browser journeys selected real downstream stops and rendered
  scheduled routes without intercepting journey/search APIs. Selection is based
  on the imported schedule at execution time, rather than a fabricated result.
- A live API snapshot observed 107 valid reported vehicle coordinates with a
  fresh vehicle feed and seven fresh official alerts. Counts vary over time.
  Invalid journey stop IDs produced HTTP 400 with a helpful message.
- GTFS audit counted 3,694 stops, 49 routes, 18,479 trips, 1,005,312 stop-time rows
  and 251,700 shape points. No configured orphan-reference, coordinate, calendar
  conflict, invalid-time or backward-time checks failed. This imported snapshot
  contains zero explicit transfer/frequency rows; engine fallback transfer rules
  and separate fixture-rule tests must not be mistaken for source rules present
  in this particular feed.

## Security and configuration review

**GitHub currently reports the repository as public.** This differs from the
previous private verification. The owner explicitly requested leaving settings
unchanged during this review. Visibility was read only; no setting was changed.
The remote branch matched the committed local baseline at the check. Current
review changes remain local and uncommitted.

A local pattern scan examined working-tree text and reachable-history text blobs
under 3 MB: 733 candidates, no matched private-key/provider-token/GitHub-token/AWS
key patterns, and no sensitive credential-file paths found in history. This is a
bounded pattern scan, not proof that every secret or personal detail is absent.
No credential values were printed or included in the report. The approved Founder
contact and test fixtures remain intentional project content. `.gitignore`
excludes environments, private keys, credentials, databases, caches and local
state. Ignoring a file does not remove any earlier copy from Git history.

Dependency checks queried the current npm and OSV services; no autofix, version
change or install was performed. Zero reported advisories does not establish the
absence of vulnerabilities. OS/base-image and browser/runtime vulnerability scans
were not performed; Docker is not installed in this test environment.

Configuration review found production fail-closed checks for real secrets,
trusted hosts, operator contact, retention approval, push/backup encryption and
persistent schedule storage; bounded requests/body sizes; cross-origin-write
checks; security headers; TLS/proxy requirements; and a single-worker persistent
SQLite deployment profile. These code/configuration checks do not establish that
an actual host has been provisioned correctly. `.env.example` contains
placeholders, is not a dotenv loader, and must not be blindly used as production
configuration. Source-package, container and server commands were not deployed.

Local `/api/health` and `/api/ready` returned 200 with active schedule coverage.
The QA server has no background push sender heartbeat; local readiness permits
this, while production readiness requires the supervised worker. Do not treat
local readiness as public-launch approval.

## Files changed

- `tests/frontend/routing-quality.browser.cjs`: explicit walking mode for each
  scenario, with existing bus/walk assertions retained.
- `tests/backend/test_routing_quality.py`: isolated faster-walk regression.
- `static/css/trip.css`: scoped foreground/background variables for contrast.
- `tests/frontend/features.browser.cjs`: inspect current worker cache.
- `README.md`: remove duplicate introduction, repair report link and link here.
- `docs/ARCHITECTURE.md`: current public navigation, walking and cache semantics.
- `docs/RUNBOOK.md`: repair report link and avoid stale version/action claims.
- `docs/RELEASE_READINESS.md`: this review and acceptance limits.

No route-engine code, backend API, schema, transit data, artwork, other page
layout, deployment configuration or dependency lockfile was changed. No files
were deleted. No commit, push, merge, rebase, branch deletion, tag, GitHub release,
settings change or deployment was performed.

## Release assessment and next steps

This is a reviewed local release candidate, not production certification.
Outstanding acceptance includes native Safari, physical iPhone/Android GPS and
permissions, human screen-reader/zoom review, slow-device animation performance,
external provider credentials/delivery, Linux/Docker with the pinned Python 3.12
image, HTTPS ingress, production secrets, moderation staffing, sender supervision,
monitoring and encrypted backup/restore on the intended host. Rule-based AYO AI
and unsupported pedestrian/Arrive By capabilities must remain honestly labeled.

1. Review `git diff --check`, `git diff --stat` and the detailed source changes.
   Visually check Trip in both site themes and review estimated-walking wording.
2. Complete physical-device/native-browser and human accessibility acceptance.
3. Decide repository visibility separately; the current instruction is to leave
   it public. Investigate/rotate credentials if any are later found in history.
4. Run the CI workflow on the intended Linux/runtime target after explicit
   publishing approval. Current local checks used Python 3.14.8/Node 24.11.0;
   configured CI uses Python 3.12/Node 22. Docker execution remains unverified.
5. Only after owner approval, commit/push the reviewed changes on
   `chore/restructure`; obtain separate approval for merge, release/tag or deploy.
   Do not run retained historical automatic-push scripts.
6. Before public application deployment, complete the operator prerequisites in
   [deployment](DEPLOYMENT.md) and [operations](RUNBOOK.md). Do not bypass
   readiness or production secret requirements to make the application start.

## Local evidence

Raw command logs and initial/final runs are retained under
`/private/tmp/ayo-release-results/` and `/private/tmp/ayo-release-*.log` on the QA
machine. These temporary files are not part of the repository and may disappear.
The test commands, source regressions, result table and limits above are the
portable record; historical archives are preserved separately. Live observations
are dated evidence and should be rerun before a later release.


### Step 2D backup automation evidence

The independent Linux backup and approved physical-retention timers,
authenticated local rotation and S3-compatible transport are
prepared. An operator must verify the units and missed-run catch-up on the
selected host, select and validate a private provider, demonstrate complete
object/version expiry, and verify restore with separately escrowed keys.
Local TLS fixtures do not establish real-provider behavior. The production
one-hour RPO and 60-minute RTO remain unverified. All existing public launch
gates remain open, including disposition of the 15 High container CVEs.
A backup archive retained past seven days remains a privacy exception even
after acknowledgment. Verify operator alert routing and review deadlines on
the selected host. Preserve the only verified recovery point while resolving
the exception. Verify daily rider-data retention independently of backup
success and check for obsolete timer definitions during installation.
