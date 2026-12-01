# Deployment

For the Docker Desktop workflow on macOS, see [Local staging](LOCAL_STAGING.md).

The repository supports a single application node using Flask, Gunicorn and local
persistent SQLite storage. This document describes the existing deployment
profile; restructuring does not authorize a deployment, provider purchase or
infrastructure change.

## Prepare a reviewed source version

Install pinned runtime dependencies from `requirements.lock` on the approved host.
The root `app.py` still exports the Flask application as `app:app`.

Create and verify a new local source package:

```sh
python scripts/ops/package_release.py --output /protected/NEW-source.tar.gz
python scripts/ops/verify_release.py /protected/NEW-source.tar.gz --sha256 RECEIPT_HASH
```

These commands do not publish or deploy. Keep the checksum receipt separately and
retain the previous approved artifact. Packages include templates, application
assets, backend services and bundled data; they exclude secrets, runtime databases,
virtual environments and the historical source archive.

## Data and configuration

The bundled CSV source is `data/google_transit/`. Prepare or select a matching
schedule index before starting production. Do not rebuild an active index during
a code relocation. For a separate candidate use explicit absolute `GTFS_DIR` and
`SCHEDULE_DB` values; stage and audit with `scripts/gtfs/stage_gtfs.py` and
`scripts/gtfs/audit_gtfs.py`. Review coverage per service date and retain the old
matching CSV/index pair.

The existing default databases remain `instance/schedule.sqlite` and
`instance/community.sqlite`. Existing Compose state volumes and explicit database
environment paths are unchanged. Protect writable state, encryption keys and
backup destinations; do not put secrets in Git or image layers.

`.env.example` documents settings, not a dotenv loader. The full production
requirements, including named moderators, support contact, retention approval,
push encryption, backup encryption, allowed hosts and trusted proxy settings,
are in [the operations runbook](RUNBOOK.md).

An operator environment explicitly using the former bundled path `google_transit`
must use `data/google_transit` for this source version. External cron/systemd jobs
must also reference the relocated scripts. No installed job is changed by this
checkout operation.

## Process and container entry points

```sh
python scripts/ops/start_production.py
```

This validates existing storage/configuration and starts Gunicorn using
`gunicorn.conf.py` and `app:app`. It does not rebuild a schedule on restart.
The existing profile remains one gthread worker, four threads, and the configured
loopback/private-network bind. No concurrency, port or TLS setting changes are
part of restructuring.

`Dockerfile` retains its pinned Python image, non-root user and persistent
`/app/instance` volume. Its command now points to the nested production launcher.
`deploy/compose.yaml` runs the app, alert sender and Caddy. Build the proxy
artifact from `deploy/Dockerfile.caddy` with
`deploy/` as its build context. Set `CADDY_IMAGE` to the scanned artifact's
immutable digest reference, and retain the previous reference for rollback.
The Debian and Alpine security package pins require the exact versions to remain
available from the signed distribution repositories. A superseded pin should be
reviewed and updated before rebuilding.

Review `docker compose -f deploy/compose.yaml config --quiet` on
the approved host with protected settings before any separately approved startup.
Local checks do not certify Docker/Linux execution.

### Production container controls

- App and worker run as UID 10001 with all capabilities dropped,
  `no-new-privileges` and read-only root filesystems. Their writable paths are the
  shared state volume and private `/tmp` mounts with `noexec,nosuid,nodev`. The
  protected secrets directory mounts read-only and must exist before starting.
  App code in the image is root-owned. New state directories use mode 0700.
  Verify ownership and permissions on reused volumes separately.
- Caddy retains UID 0 to preserve access to existing root-owned certificate
  and configuration volumes without changing their ownership. Its root
  filesystem is read-only, privilege escalation is disabled, and
  `NET_BIND_SERVICE` is the only granted capability. It permits binding ports
  80 and 443 on Linux hosts that reserve ports below 1024.
  `/data` and `/config` remain persistent and writable for Caddy's certificate
  and configuration storage. Caddy's admin API is disabled, and certificate
  trust-store installation is disabled inside the container. Updates use a
  controlled service restart. A compromised Caddy process could still read or
  alter its certificate keys and writable configuration, proxy traffic, and
  reach Gunicorn over the private network. Keep those volumes private and
  verify their ownership and mode on the production host. A future switch to
  a non-root proxy requires a separate plan to migrate and verify those volumes.
- Only Caddy publishes ports: 80/TCP for HTTP redirects and ACME HTTP challenges,
  443/TCP for HTTPS and 443/UDP for HTTP/3. Caddy and Gunicorn communicate on
  a dedicated internal network. The app and worker have separate egress
  networks. They share SQLite state and the required secrets mount. Caddy mounts
  neither. Docker host firewall and Docker daemon access are separate trust
  boundaries. The bridges separate services and do not provide an outbound
  destination allowlist.
- Gunicorn has a 30-second graceful timeout and a 45-second container stop
  window. The worker handles termination, finishes its current operation,
  stops taking on new sends and clears its readiness heartbeat under the
  existing exclusive lock. Caddy's 30-second grace period fits within its
  45-second container stop window. The Caddy readiness listener binds only to
  container loopback and checks the app's existing schedule and worker readiness.

Production connects directly to the three official MCTS HTTPS feeds, with no
provider credentials, and optionally to Geoapify for consented address search
and walking directions. Production does not run the staging relays. Startup
checks configuration without making third-party health a prerequisite to serving
scheduled transit. Configured providers still need working DNS and TLS egress.
Allow outbound HTTPS for MCTS, optional Geoapify, supported Web Push providers,
and the selected Caddy ACME issuer. Review inherited standard proxy environment
variables on the host, since outbound HTTP clients can honor them. If a host
uses an outbound proxy, exclude loopback in `NO_PROXY` for local health checks.
Browser weather remains a direct Open-Meteo request under the existing CSP. See
[the runbook](RUNBOOK.md#3-secrets-and-full-release-configuration) for the
environment variables.

#### Ingress strategy pending hosting selection

For direct ingress, Caddy terminates TLS and creates its own forwarding headers.
Gunicorn does not independently trust forwarding headers. Flask trusts one hop
from Caddy for scheme and client IP only. Do not add arbitrary trusted networks
or increase the proxy hop count. Keep Caddy's private backend network limited to
the app and proxy.

If an edge proxy or tunnel is selected, decide where TLS terminates and how the
origin authenticates the edge before changing forwarding trust. For a public
origin, restrict ingress to the approved edge or use authenticated origin
transport. With a private tunnel, remove unnecessary host publications. Verify
the selected edge's actual header overwrite rules, authenticated trust boundary,
origin bypass resistance, request limits and preservation of per-client rate
limits. Verify public issuance and renewal, including the challenge method and
writable certificate storage, on the chosen host. Local internal TLS does not
verify public ACME issuance, renewal or origin isolation.

#### Production-only verification before opening traffic

- If Cloudflare is selected, choose the edge-to-origin transport and TLS
  termination points, verify which forwarding headers the edge overwrites,
  and scope Caddy's trust to the authenticated edge path. Verify that the
  actual firewall prevents bypassing the edge and that Gunicorn is unpublished.
- Confirm public certificate issuance and renewal for the chosen challenge
  and verify certificate storage permissions across a native restart.
- Test live consent-based address geocoding with the production Geoapify
  credential. Verify opt-in Web Push on physical devices with the production
  configuration, without using rider subscriptions for testing.
- Verify startup, effective UID and capabilities, readiness, shutdown,
  persistence and provider egress on the native production host. Refresh the
  vulnerability DB, scan the exact immutable app and Caddy artifacts for
  the chosen architecture, and triage the remaining High findings documented
  below before accepting production risk.

### Container security review, November 30, 2026

The app remains on Python 3.12.16 and Debian 13. The proxy remains on Caddy
2.11.9 and Alpine 3.24. Both bases use immutable digests, the selected security
packages use exact versions, and the application dependency locks are unchanged.
Production Compose requires an explicit, nonempty `CADDY_IMAGE` and has no
default. An operator can still select an old image explicitly. Remove stale
environment values and confirm the resolved image matches the reviewed digest
before any approved release. Retaining an old digest for recovery does not
authorize use of the vulnerable image.

#### Scan evidence

[Sanitized scan evidence](container-scan-2026-11-30.tsv) records every
package–advisory match, including Unknown severity, with installed and fixed
versions as reported by Trivy. A blank fixed version means the scanner supplied
none. Columns count occurrences per artifact. The updated ARM64 and AMD64 scans
had identical normalized findings, so their columns represent **each** architecture.
The prior images are the actual ARM64 staging baseline.

Trivy 0.76.2 used vulnerability DB schema 2, updated
`2026-11-30T18:59:40.775340427Z`. The scans used exact Docker archives,
comprehensive matching, the vulnerability scanner, and OS and library package
coverage. No findings were suppressed. This detects known advisories for
recognized distro packages, Python packages and Go binaries. It does not establish
affected call paths, discover unknown vulnerabilities, audit runtime or host
configuration, or substitute for secret and application security reviews.
[Trivy vulnerability scanning](https://trivy.dev/docs/latest/guide/scanner/vulnerability/)

| Artifact | Architecture | Platform manifest SHA-256 | Critical / High / Medium / Low / Unknown |
| --- | --- | --- | --- |
| Previous app | ARM64 | `53c1abf102f00a22b02d6c3d37a0e1e57a427d84da655cabda279f54e904fdd9` | 0 / 55 / 111 / 84 / 15 |
| Updated app | ARM64 | `513a1631636834ba7a4fc2dc16064cc8739b5c3bceec9b243c21c247c09b5fdd` | 0 / 53 / 84 / 82 / 13 |
| Updated app | AMD64 | `6fdee26af4ef5257d6d37318345c6809b010ca20579810cd471f46a4dec9cf0b` | 0 / 53 / 84 / 82 / 13 |
| Previous Caddy | ARM64 | `9ee998103a2bc0d4392bbe9738b4069da1562d6920b3cd8088cfd098a8270120` | 0 / 2 / 14 / 4 / 1 |
| Updated Caddy | ARM64 | `af6746472027a2b351c530dd77305a4ff5084218c1fb63d67b7cc0884476eed4` | 0 / 2 / 7 / 0 / 1 |
| Updated Caddy | AMD64 | `238218b1dd40eadc52a0ff59d66bc4eda0ff32ccb33013f1aeea4ed932b02137` | 0 / 2 / 7 / 0 / 1 |

To repeat the package check from the repository root, use a compatible local
Docker builder and a verified Trivy 0.76.2 binary. Use a protected scratch
directory for raw output. A fresh DB, mutable upstream repository indexes,
the build context (including documentation), and build metadata can change the
resulting findings or digests. For exact historical comparison use the same
artifact and DB. The table identifies the local artifacts scanned before this
documentation was added. It does not list published registry images.

```sh
scan_dir="$(mktemp -d)"
trivy image --download-db-only --cache-dir "$scan_dir/cache"
for arch in arm64 amd64; do
  docker buildx build --platform "linux/$arch" --load -t "ayo-scan-app:$arch" .
  docker buildx build --platform "linux/$arch" --load -t "ayo-scan-caddy:$arch" \
    -f deploy/Dockerfile.caddy deploy/
  for image in app caddy; do
    docker image save -o "$scan_dir/$image-$arch.tar" "ayo-scan-$image:$arch"
    trivy image --cache-dir "$scan_dir/cache" --skip-db-update \
      --scanners vuln --pkg-types os,library --detection-priority comprehensive \
      --format json --output "$scan_dir/$image-$arch.json" \
      --input "$scan_dir/$image-$arch.tar"
  done
done
```

When recording comparisons, retain only result type, advisory ID, severity,
package name, installed version, fixed version and the count for each artifact.
Record the scanner and DB versions and platform manifest digests alongside those
records. Keep raw reports and image archives out of Git.

#### Remaining High findings and launch checks

The app has 53 High package matches across the following 13 unique Debian CVEs.
The November 30 Trivy DB listed no fixed Debian 13 package for these matches.
Use the [Debian Security Tracker](https://security-tracker.debian.org/tracker/)
to check for current supported backports before release.

| Debian package family | High CVEs | Reachability and potential mitigation |
| --- | --- | --- |
| SQLite | `CVE-2026-119373`, `CVE-2026-119374`, `CVE-2026-119379` | Used at runtime for schedule and community data. Reachability of the affected SQLite operations is undetermined. Restrict database file access and keep imported GTFS and restore inputs trusted. Review affected operations against actual SQL and import paths. |
| OpenSSL | `CVE-2026-107494`, `CVE-2026-124709` | Python uses OpenSSL for outbound TLS. Caddy terminates inbound TLS in a separate image. Reachability of the affected OpenSSL operations is undetermined. Keep certificate verification enabled and review outbound TLS and the affected OpenSSL features. |
| util-linux | `CVE-2026-76642`, `CVE-2026-78408`, `CVE-2026-78409`, `CVE-2026-78410` | Packages are installed. The app entry point does not invoke login or mount tools. Review indirect callers and retain the non-root user, read-only root filesystem and dropped capabilities. |
| ncurses | `CVE-2025-69720` | Installed in the base. No terminal interaction is expected while serving requests. Confirm indirect use before considering a smaller base. |
| systemd / udev libraries | `CVE-2026-16742` | Libraries are installed. Neither systemd nor udev is launched by the app entry point. Verify indirect linkage and keep host devices and privileged mounts out of the app container. |
| libacl | `CVE-2026-54369` | Installed. No public route invoking the vulnerable library operation has been established. Keep filesystem access restricted to required mounts and validate indirect use. |
| Perl | `CVE-2026-9538` | `perl-base` is installed. Flask and the worker start through Python. Verify whether runtime subprocesses can reach the affected Perl code before considering package removal. |

Caddy has two remaining High matches in its compiled Go modules. No Alpine OS
package matches remained.

| Caddy finding | Installed and fixed versions | Reachability and potential mitigation |
| --- | --- | --- |
| `CVE-2026-78661` | `golang.org/x/net v0.60.0`. Upstream fix in `v0.62.0`. | The advisory concerns HTML parsing. The reviewed proxy configuration forwards requests and has no explicit HTML parsing handler. Verify the affected symbols and request paths in the exact Caddy build. Prefer a supported Caddy release with the fixed module. [Go advisory](https://pkg.go.dev/vuln/GO-2026-6860) |
| `CVE-2026-116587` | `github.com/go-jose/go-jose/v3 v3.0.5`. No patched v3 is listed. The maintainer fixed v4 in `v4.1.6`. | The advisory concerns parsing an RSA JSON Web Key. The reviewed proxy configuration does not expose a JWK handler. Check whether any enabled module can parse public-input JWKs. Keep administrative interfaces private and prefer a supported Caddy build that removes the affected dependency or uses the fixed v4 line. [Go JOSE advisory](https://github.com/go-jose/go-jose/security/advisories/GHSA-mgcc-cww5-fp2q) |

Before public traffic, review or patch the remaining findings with the
production ingress and module configuration in view. Rescan the exact immutable
artifacts for the chosen architecture with an updated DB. Verify startup, the
worker, database access and persistence, real provider data, and public TLS and
headers on the actual host. The ARM64 staging run and emulated AMD64 checks
leave native production behavior, reachability and risk acceptance open.

#### Local regression evidence

- Both ARM64 and AMD64 app and Caddy images built and were scanned. The app and
  workers retain the `ayo` user (UID 10001), read-only root filesystem and dropped
  capabilities. The existing Caddy user and container settings were preserved.
- The full host pytest suite passed 167 tests. Unittest discovery passed 160
  tests inside each architecture's app image. The frontend unit suite passed 44
  tests. These runs recorded zero failures or skips.
- All 26 browser suites passed. Twenty used an isolated fixture container,
  three used Trip Planner fixtures over staging HTTPS and three used real MCTS
  data over staging HTTPS. The HTTPS runs were verified with certificate checks
  enabled in Chrome and WebKit. Community reports, expiry, saved journeys and
  service-worker upgrade were covered with fixtures. No synthetic reports were
  submitted to the staging database.
- The scanned ARM64 staging images passed readiness and worker-health checks.
  Both SQLite databases passed read-only `quick_check`. The database file and
  volume identities and the staging CA fingerprint matched across the restart.
  Live static stops, fresh arrivals and vehicles, and a consented Geoapify
  walking lookup passed. Address geocoding was disabled on staging and covered
  by fixtures.
- Production Compose rendered with explicit placeholder configuration. The
  unchanged production Caddyfile validated on both architectures, with existing
  warnings about forwarded-header configuration and formatting. Staging HTTPS
  returned the expected security headers.

The Step 1C maintenance units are superseded by the Step 2D units below.
On a candidate Linux host, review the existing unit and its drop-ins before
replacement. Installing or restarting system services requires operator action.

### Step 1G candidate scan

Trivy 0.76.2 scanned saved archives of four locally rebuilt candidates with
the vulnerability and secret scanners, OS and library package coverage, and
comprehensive detection. The freshly downloaded DB was published at
`2026-11-30T18:59:40.775340427Z`, matching the Step 1B advisory snapshot.
The same package–advisory totals appeared on both architectures. Zero secret
signatures appeared in the image reports. There were no scan suppressions.
[Trivy coverage and detection](https://trivy.dev/docs/latest/guide/scanner/vulnerability/)

| Image | Platform manifest SHA-256 | Critical / High / Medium / Low / Unknown |
| --- | --- | --- |
| App ARM64 | `42f45d2fcca956ae70ea7ebdaf5d6cbfcc1f64c4847467986eafa177929e36b0` | 0 / 53 / 84 / 82 / 13 |
| App AMD64 | `01b482dc50d6835a18d5011afbe4adcdc36e78042163a7a67f9f51d150c8d7a7` | 0 / 53 / 84 / 82 / 13 |
| Caddy ARM64 | `af6746472027a2b351c530dd77305a4ff5084218c1fb63d67b7cc0884476eed4` | 0 / 2 / 7 / 0 / 1 |
| Caddy AMD64 | `238218b1dd40eadc52a0ff59d66bc4eda0ff32ccb33013f1aeea4ed932b02137` | 0 / 2 / 7 / 0 / 1 |

The application match records include 226 Debian OS entries and six Python
entries for bundled pip. The Caddy matches are all Go binary findings. The
normalized version, advisory and severity records matched the existing
[sanitized Step 1B evidence](container-scan-2026-11-30.tsv) for the updated
artifacts. The application archives include the SQLite fix and were built
before the audit documentation was entered. The digests identify local scan
artifacts. Build and scan the exact deployable images again for the eventual
host. Development `npm audit` returned zero advisories and `pip check` found no
broken dependencies. These checks do not establish code-path reachability.

#### Open High findings and release disposition

Trivy reported no fixed Debian 13 versions for the 13 High CVEs below.
Versions in other releases are references for evaluating a supported
backport or a future base update. Keep the reviewed distro packages until
that change is approved. The two Caddy High matches require an upstream
rebuild or a reviewed alternative release. Do not publish with an
undispositioned High finding.

| High CVE | Installed component and available fix | Applicability, mitigation and recommended action | Launch disposition |
| --- | --- | --- | --- |
| [CVE-2026-119373](https://security-tracker.debian.org/tracker/CVE-2026-119373), [CVE-2026-119374](https://security-tracker.debian.org/tracker/CVE-2026-119374), [CVE-2026-119379](https://security-tracker.debian.org/tracker/CVE-2026-119379) | `libsqlite3-0 3.46.1-7+deb13u2`. Upstream 3.54.0 contains the fixes. | Candidate SQLite enables FTS5 and session support. The first two affect FTS5 operations; the third affects session changesets. Both candidate databases contain ordinary tables. Application code review found no FTS or changeset processing in rider paths. Keep databases, restore inputs and GTFS imports trusted and private. Evaluate a supported backport and verify production schema and restore provenance. | Conditional on trusted storage/imports and owner disposition. |
| [CVE-2026-107494](https://security-tracker.debian.org/tracker/CVE-2026-107494), [CVE-2026-124709](https://security-tracker.debian.org/tracker/CVE-2026-124709) | `libssl3t64`, `openssl` and `openssl-provider-legacy` at `3.5.9-1~deb13u1`. Upstream lists 3.5.10 with fixes scheduled after this review. | Both affect OpenSSL QUIC paths. The app uses OpenSSL 3.5.9 for outbound TLS over TCP, and inbound HTTP/3 is in Caddy's separate Go implementation. No OpenSSL QUIC path is configured. Retain transport separation and verify the supported point release or backport when available. [Upstream version list](https://www.openssl-library.org/news/vulnerabilities-3.5/index.html) | Conditional on preserving transport separation and owner disposition. |
| [CVE-2025-69720](https://security-tracker.debian.org/tracker/CVE-2025-69720) | ncurses packages at `6.5+20250216-2`. Upstream fix in 6.5-20251213. | The affected path is the `infocmp` command. The app entrypoint and request paths reviewed do not invoke it. Keep untrusted terminal files out of the container and update through the supported base. | No independent blocker in the reviewed profile. Recheck if terminal tooling is added. |
| [CVE-2026-16742](https://security-tracker.debian.org/tracker/CVE-2026-16742) | `libsystemd0` and `libudev1` at `257.13-1~deb13u1`. Debian 262.2-1 is listed fixed in later suites. | The vulnerable service is systemd-homed, absent from the app candidate. Preserve the current entrypoint and omission of host device mounts. Track a supported backport. | No independent blocker for the tested image. |
| [CVE-2026-54369](https://security-tracker.debian.org/tracker/CVE-2026-54369) | `libacl1 2.3.2-2+b1`. Fixed source package `2.4.0-1` is listed in later Debian suites. | The issue needs a privileged pathname-based ACL caller. The app runs as UID 10001 without capabilities. No rider-driven ACL operation was identified. Restrict mounts and reassess if privileged host tooling is introduced. | No independent blocker under the verified app privileges. |
| [CVE-2026-76642](https://security-tracker.debian.org/tracker/CVE-2026-76642), [CVE-2026-78408](https://security-tracker.debian.org/tracker/CVE-2026-78408), [CVE-2026-78409](https://security-tracker.debian.org/tracker/CVE-2026-78409), [CVE-2026-78410](https://security-tracker.debian.org/tracker/CVE-2026-78410) | util-linux package family at `2.41.5-0+deb13u1` with epochs on some binaries. Debian `2.42.4-1` is fixed in later suites. Exact binary names and versions are in the TSV. | The advisories involve privileged mount or namespace operations. The app drops all capabilities, uses a read-only root and enables no-new-privileges. None of the app entrypoints executes those administrative tools. Verify native container confinement and update the base when supported. | No independent blocker for the tested unprivileged container. |
| [CVE-2026-9538](https://security-tracker.debian.org/tracker/CVE-2026-9538) | `perl-base 5.40.1-6+deb13u1`. Upstream Archive::Tar 3.10 fixes the affected module. Debian `5.44.0-3` is listed fixed in later suites. | Source-package match. The candidate Perl could not import Archive::Tar, and the app does not use Perl to unpack rider input. Preserve that boundary and track the distro update. | No independent blocker under the tested image. |
| [CVE-2026-78661](https://pkg.go.dev/vuln/GO-2026-6860) | Caddy Go `golang.org/x/net v0.60.0`. Fixed upstream in `v0.62.0`. | Affects HTML parsing. Adapted production config exposes reverse proxy, encoding and request-size handling and no template/HTML parsing handler. Reachability through compiled transitive code remains unproven. Prefer a supported patched Caddy build and verify production modules. | Hold for patched Caddy or reviewed reachability disposition. |
| [CVE-2026-116587](https://github.com/go-jose/go-jose/security/advisories/GHSA-mgcc-cww5-fp2q) | Caddy Go `go-jose/v3 v3.0.5`. No patched v3 listed. Fixed v4 is `v4.1.6`. | Affects RSA JWK parsing. No public JWK handler is configured, and the admin API is disabled. Certificate issuer interactions and compiled transitive paths still need review for the actual host. Prefer an upstream Caddy build that upgrades or removes the affected module. | Hold for patched Caddy or reviewed reachability disposition. |

### Moderator authentication preflight

Set either a nonempty `MODERATOR_TOKENS` JSON object with distinct named
credentials or a single `MODERATOR_TOKEN` in the protected environment.
Put only the selected mode's variables in the protected `AYO_ENV_FILE`.
Production Compose does not inject defaults for the unused variables. Omit
those entries entirely instead of assigning an empty string. Startup rejects missing,
malformed, blank, placeholder and conflicting moderator settings before
starting Gunicorn. Use [the runbook](RUNBOOK.md#5-moderator-operation-and-abuse)
for generation, storage and rotation.

On the approved production host, confirm moderator CLI access through the
selected TLS ingress, and confirm unauthorized, incorrect and revoked tokens
receive HTTP 401. Verify expected audit attribution in an isolated store and
that proxy and app logs omit Authorization headers. Preserve real rider data
during verification.

## Release, verification and rollback

`bash deploy/release.sh` and `bash deploy/rollback.sh` remain dry runs without
their explicit apply flags. Apply requires separate deployment approval and the
reviewed artifact, environment, state and schema compatibility. Do not execute
apply merely to check paths.

Before opening traffic, verify HTTPS/ingress, `/api/health`, `/api/ready`, active
GTFS coverage, sender heartbeat, actual named-stop journeys, map/source freshness,
moderation isolation, backups/restore and device acceptance. Readiness alone does
not establish current upstream data. Follow [the runbook](RUNBOOK.md) for encrypted
backup, new-path restore, incidents and rollback. Preserve current rider state.

## Browser compatibility during asset migration

Canonical assets use `/static/js/`, `/static/css/` and `/static/img/`. Fixed legacy
URLs remain aliases to the same files; `/static/privacy.html` remains available
through Flask's template route. The worker stays at `/sw.js` with scope `/`, and
both manifest locations, IDs and start URLs remain stable. The shell cache advances
from v26 to v27 using the existing user-controlled update flow. APIs are not cached
as live data, and favorites/storage keys are unchanged.

### Local encrypted community backups

The opt-in Compose backup job uses the reviewed AYO application image as a
tool image. It runs as UID/GID 10001 with a read-only root and state volume,
no network, no Linux capabilities, no-new-privileges and disabled core dumps.
Provision a dedicated local output directory owned by UID 10001 with mode
0700. Provision a separate regular Fernet key file readable by UID 10001 with
mode 0400 or 0600. Set `AYO_BACKUP_HOST_DIR` and `AYO_BACKUP_KEY_FILE` to
their protected host paths. The backup job mounts only that key and does
not inherit the app environment. Keep the existing application startup key
configuration until its separate deployment review. Choose a nonsecret
`AYO_BACKUP_KEY_ID`, escrow the key independently, and retain old keys while
their archives are recoverable. Avoid putting keys in shell command lines,
archive metadata, logs or Git.

From the checkout root on a host with Python 3 and Docker Compose, set the
production Compose variables and build the reviewed tool image locally. Run:

```bash
bash deploy/backup-community.sh \
  --source /app/instance/community.sqlite \
  --destination "/backups/community-$(date -u +%Y%m%dT%H%M%SZ).sqlite.enc" \
  --key-file /run/backup.key --key-id "$AYO_BACKUP_KEY_ID" \
  --release "$AYO_SOURCE_RELEASE_ID"
```

For a standalone invocation, verify that the supplied source release ID
identifies the release serving the database. The pre-release hook checks the
running app image tag against this ID and aborts if backup verification fails.
Use one dedicated destination per community store to serialize concurrent
jobs. The backup opens its source with SQLite `mode=ro` on a read-only
mount and uses the Online Backup API.

Use the wrapper for active, idle or stopped Compose deployments. SQLite may
remove WAL and SHM when its last connection closes. The wrapper starts a
short-lived coordinator as the existing database UID on the same state volume.
SQLite opens the existing database in `mode=rw` with `query_only` enabled
and initializes its own sidecars. The coordinator checks the existing WAL
mode, finalizes its bootstrap query before declaring readiness, and holds
only the connection across the backup. This leaves checkpoints free to run.
The coordinator has no key or backup mount, no network and no capabilities.
Its state mount is writable because SQLite must manage its own sidecars and may
checkpoint existing commits during recovery or close. It does not run app schema
initialization or change rider records. Readiness is bounded to 15 seconds
and the coordinator exits after a bounded hold even if the wrapper disappears.

The wrapper assigns unique names and an invocation label to the coordinator
and backup containers. On INT, TERM or HUP it stops and removes only its own
containers. It lets an in-flight Compose create finish within a short deadline
before cleanup, and checks ownership before acting on a container. Cleanup
attempts graceful stop for up to three seconds before Docker forces termination.
It reports cancellation with a nonzero status and preserves any verified
archive already published. The pre-release script forwards cancellation and
waits for cleanup before returning. The supervisor releases success output
only after a successful archive check and confirmed container cleanup.

An uncatchable kill, Docker daemon failure or complete host failure can leave
containers or incomplete ciphertext temporary files. The container watchdogs
bound normal process lifetime while Docker is functional. If cleanup cannot
be confirmed, use the reported invocation label to inspect that pair before
removing it. Other invocations and existing verified archives should be left
in place.

The wrapper can create a recovery point from an existing stopped state volume
without starting the web or worker services. The release script separately
requires a running app matching the declared prior release for an upgrade.
On the selected production host, verify permissions on DB, WAL and SHM files
for a live writer, and check backup duration and writer contention under load.

The maximum source size is **32 MiB**, with a warning from **24 MiB**.
The container memory cap is **512 MiB** with no additional swap allowance
where the host enforces cgroups. It covers SQLite pages, serialized bytes,
the manifest envelope, Fernet processing and independent verification.
The internal deadline is **90 seconds**, with a Docker command watchdog
sending termination at **95 seconds** and escalating after **5 seconds**.
Allow at least **twice the snapshot size plus 4 MiB** of free space
for each run, in addition to space occupied by retained archives. A failed
run leaves previous archives intact. A private ciphertext temporary name
can remain after forced termination. The next job cleans reserved names
under the directory lock. If directory sync fails after publication, assess
the already verified but potentially non-durable output before relying on it.

The format starts with `AYO-COMMUNITY-1` and a newline. A Fernet token
authenticates an encrypted JSON manifest line and standalone SQLite bytes.
The manifest records format and database type, conservative backup start
and snapshot completion times in UTC, source release, validated schema
fingerprint, SQLite version, byte length, plaintext SHA-256 and key ID.
The command prints the independently verified ciphertext SHA-256 for
transfer checks. Keep plaintext checksums inside the authenticated envelope.
Fernet tokens expose their creation time and approximate size. In-memory
processing avoids plaintext backup files. Plaintext and key bytes can
still be exposed through host swap, crash dumps or privileged memory
inspection. Verify host swap, crash-dump and operator access controls.

The existing restore command accepts both version 1 and legacy Fernet
archives. Keep restore output on separate protected storage. Step 2B
does not change restore cutover. The Step 2D Linux timer and archive policy
are described below. The approximately 93 MiB schedule follows
the verified rebuild path using the exact GTFS and release inputs.


### Isolated database recovery

Follow the [recovery runbook](RUNBOOK.md#isolated-disaster-recovery) before
activating any recovered state. The recovery CLI authenticates encrypted
archives, checks size, schema and relationships, and publishes a private
recovery database into a newly created directory. It preserves community
and moderation history for reconciliation, removes restored push and worker
state, and closes the current UTC-day Geoapify request budgets conservatively.
Use separate storage under the app UID and keep ingress and provider egress
disabled for acceptance. Normal backup timers, archive uploads and rotation
remain separate operational work.

The bundled timetable drill rebuilt 97,632,256 bytes per index. Two independent
builds matched logically and used 195,264,512 bytes for the two complete
indexes, excluding the input files and scratch space. The logical SHA-256 was
`764734ae0f6d1a7fd15220c0481e847f1626d1fca139b95fb25b9341c0ba68e2`.
The bundled index covered August 23, 2026 through March 6, 2027. Record the
JSON output from `verify_schedule_recovery.py` with the verified release
receipt for operational recovery. It reports individual source hashes and
table counts.

Bundled MCTS GTFS SHA-256 values from the isolated drill:

| File | SHA-256 |
| --- | --- |
| `agency.txt` | `40f14341ecbac488ddd11fce09e1d39dd883996c83c188f918cc0a7208f0f8c7` |
| `calendar_dates.txt` | `335eced607d19561ee2e30427c0e88dc62fc99e5e16275c256278db66c129a31` |
| `fare_attributes.txt` | `0d18dc4683badcd7a23333699e05cd46892fc24ca26d55683dc38840a321fc65` |
| `fare_rules.txt` | `eeea1fd966cc06166a84aa054399e3ce485db4e038db9dde72dc29b4c813c43c` |
| `routes.txt` | `8e9b0dc45d821fa20a19b76bf0a86cf145d6c2a9a996c8096e2403a602e042e2` |
| `shapes.txt` | `c7366ae637a0867e2cae00c22bc8343e712a1e9bacb4a4061ddccc759b08a147` |
| `stop_times.txt` | `5c1383e84f1f9d34fc5f6326abe62256affb3a4713d164eb73f340e639a8ddad` |
| `stops.txt` | `03a452011f63281e146bd2207f52451d9cc86482868a80e4475cd9a4bdc52f59` |
| `trips.txt` | `7362eb14009b43cffe2c6cba35cb6325b0f37d610722e565859a5f746c4e350a` |

### Scheduled backups and off-server preparation

Use the existing `ayo-maintenance.timer` and `ayo-maintenance.service` on the
eventual Linux Compose host. The timer runs at minutes 00 and 30 UTC.
`Persistent=true` schedules one catch-up invocation after a missed calendar
run when the timer restarts. It cannot recreate historical snapshots. The
service has an eight-minute timeout. Verify the scheduler on the candidate
host before enabling it. Replace the previous unit rather than enabling a
second backup timer. The half-hourly timer does not run physical database retention.

Install the separate `ayo-physical-retention.timer` and
`ayo-physical-retention.service` for the existing daily purge. The daily timer
uses `Persistent=true` and a delay of up to five minutes, matching the previous
cadence. It runs the purge-only command inside the running app container,
where the existing production `RETENTION_APPROVED=1` setting is required.
The Compose project and environment references must match those of the app.
The purge command has a 45-second subprocess deadline and a per-store lock.
SQLite obtains its writer reservation before any deletions. The systemd
service has a two-minute start timeout and reports failures separately.
A backup failure does not disable the separate daily service.

For upgrades, stop the previous `ayo-maintenance.timer`, inspect and remove or
reconcile obsolete unit overrides, replace its service and timer definitions,
install the purge-only pair, reload systemd, then enable the two reviewed
timers on the approved host. Inspect `systemctl list-timers --all` and confirm
exactly one backup timer and one independent daily physical-retention timer.
Check that no old combined backup-and-purge scheduling remains. Test actual
catch-up after reboot on the candidate host before relying on either timer.

Both services read protected `/etc/ayo/compose.env` for the shared Compose
project configuration. Only the backup service reads `/etc/ayo/backup.env`
for the settings below. Keep these files and associated credentials
outside Git and readable only by the relevant operator or service.

| Setting | Purpose |
| --- | --- |
| `AYO_RELEASE_ID` | Locally built tool image and selected deployment release |
| `AYO_BACKUP_HOST_DIR` | Dedicated local directory, mode 0700, owned by the job UID and writable by the container database UID 10001 |
| `AYO_BACKUP_KEY_FILE`, `AYO_BACKUP_KEY_ID` | Protected active Fernet key and nonsecret ID |
| `AYO_BACKUP_KEYRING` | Optional private directory containing retired keys as `<key-id>.key` for retained archives, with a maximum of seven retired IDs |
| `AYO_BACKUP_DELIVER` | Set to `1` only after provider verification and authorization |
| `AYO_BACKUP_S3_ENDPOINT`, `AYO_BACKUP_S3_BUCKET`, `AYO_BACKUP_S3_REGION` | Private S3-compatible HTTPS destination |
| `AYO_BACKUP_S3_CREDENTIALS` | Dedicated mode-0600 AWS credentials file with a default profile |
| `AYO_BACKUP_REMOTE_POLICY` | Operator attestation `private-no-hidden-versions-seven-days-reviewed` after validating the bucket policy |

The host must have Python with the existing locked application dependencies,
Docker Compose, and a reviewed AWS CLI supporting conditional `put-object`.
The job user needs Docker socket access. Treat that identity as privileged
and restrict logins, configuration and file ownership accordingly. Configure
the filesystem mapping so the host job and non-root container can use the same
private output directory. Pin the release settings to the live deployment
and update them when the deployment changes.

The scheduler invokes the same WAL-safe wrapper as pre-release backup. A
private host invocation lock prevents concurrent wrapper jobs on that backup
directory. Archive retention takes that invocation lock and the exclusive archive-directory
lock. Restore takes a shared lock through archive authentication, then uses
independent memory and output storage. Use a local filesystem supporting
flock and atomic same-filesystem publication. Use the same canonical backup
directory for this store.

Off-server delivery uses create-only single PUT with `If-None-Match: *`,
content-derived keys, verified TLS, byte count and a complete SHA-256 readback.
A duplicate or lost acknowledgment is accepted only after the readback matches.
ETags serve solely as conditional HTTP validators. Upload and readback use at
most three attempts with bounded connection and command timeouts. The upload
identity needs create and read for verification. Use a separate read-only
restore identity, and reserve lifecycle management and deletion for an operator.
Save the private remote receipt separately for host-loss recovery. Treat
ciphertext keys and receipts as operator metadata.

Do not enable remote delivery until a test bucket proves conditional writes,
permissions, full readback, restore, and deletion of **all** object versions
within the seven-day privacy limit. Remote lifecycle is a hard upper bound and
is separate from the daily thinning applied locally. Configure expiry early
enough to cover provider cleanup lag. Verify current, hidden, noncurrent and
delete-marker behavior, and prohibit indefinite version retention, object
locks, replication or snapshots that would bypass the policy. Review lifecycle
regularly with the separate operator identity. The attestation enables the
configured transport and is not an autonomous inspection of the bucket.

Cloudflare R2 documents conditional create-only writes and bucket lifecycle
controls. Backblaze B2 documents lifecycle management for hidden versions.
B2 conditional creation and its actual deletion deadline require provider
acceptance testing before use. No provider was selected or connected for this
milestone.
[R2 conditional operations](https://developers.cloudflare.com/r2/api/s3/conditional-operations/)
· [R2 lifecycle](https://developers.cloudflare.com/r2/buckets/object-lifecycles/)
· [B2 lifecycle](https://www.backblaze.com/docs/cloud-storage-lifecycle-rules)

#### Capacity model

At 48 scheduled runs per day, budget 1,440 new snapshots per 30-day month.
The mixed local policy is modeled as 102 snapshots. A remote tier without
daily thinning can hold up to 336 snapshots at steady state before
pre-release copies and provider deletion lag. Rounded values below use
observed Fernet overhead and measured near-limit archives.

| SQLite size | One archive or recovery download | Local, 102 | Remote, 336 | Monthly upload |
| --- | ---: | ---: | ---: | ---: |
| 88 KiB | 0.12 MiB | 11.8 MiB | 38.8 MiB | 0.16 GiB |
| 1 MiB | 1.33 MiB | 136 MiB | 448 MiB | 1.88 GiB |
| 10 MiB | 13.33 MiB | 1.33 GiB | 4.38 GiB | 18.75 GiB |
| 24 MiB | 32.00 MiB | 3.19 GiB | 10.50 GiB | 45.00 GiB |
| 32 MiB | 42.67 MiB | 4.25 GiB | 14.00 GiB | 60.00 GiB |

Full verification downloads roughly the same volume as uploaded. Each retry
can add another upload and readback. Add one archive of space and upload
traffic per delivered pre-release copy if enabled later. Budget at least
256 MiB for ciphertext workspace and interrupted attempts at the upper size,
plus filesystem overhead, WAL and isolated restore space. Reserve the full
512 MiB backup and 64 MiB coordinator limits plus up to 512 MiB for the
scheduled host process, then add simultaneous app, worker, proxy and OS demand.
At the 32 MiB profile, a complete rotation scan can read about 4.25 GiB
and revalidate each archive. Measure rotation I/O and candidate-host backup
duration before sizing. Estimate provider cost from retained
GB-month, requests and verified readback traffic at the time of selection.


Published pricing reviewed on December 1, 2026 lists R2 Standard storage
at $0.015 per GB-month and B2 storage starting at $6.95 per TB-month. R2
lists no direct egress charge. B2 advertises included egress up to three
times average stored data, then charges for additional egress. At the 32 MiB
profile the roughly 60 GiB monthly verification downloads can exceed that
B2 ratio. These rates are planning inputs. Confirm account allowances,
region, request rounding and actual retention before estimating a bill.
[R2 pricing](https://developers.cloudflare.com/r2/pricing/)
· [B2 pricing](https://www.backblaze.com/cloud-storage/pricing)
