#!/usr/bin/env bash
# Operator-only, explicit apply. Never called automatically by the development agent.
set -euo pipefail
if [[ "${1:-}" != "--apply" ]]; then
  echo 'No deployment performed. After approval: release.sh --apply [--first-install]'
  exit 0
fi
: "${AYO_RELEASE_ID:?set the reviewed release ID}"
: "${AYO_ENV_FILE:?set protected production env path}"
: "${CADDY_IMAGE:?set tested immutable Caddy image digest}"
if [[ ! "$AYO_RELEASE_ID" =~ ^[a-f0-9]{16}$ ]]; then echo 'Invalid reviewed release ID' >&2; exit 2; fi
compose=(docker compose -f "$(dirname "$0")/compose.yaml")
"${compose[@]}" config --quiet
if [[ "${2:-}" != "--first-install" ]]; then
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  : "${AYO_SOURCE_RELEASE_ID:?set the currently running reviewed release ID}"
  : "${AYO_BACKUP_KEY_ID:?set the nonsecret backup key identifier}"
  [[ "$AYO_SOURCE_RELEASE_ID" =~ ^[a-f0-9]{16}$ ]] || { echo 'Invalid source release ID' >&2; exit 2; }
  running_release=$("${compose[@]}" ps --status running --format '{{.Image}}' app)
  [[ "$running_release" == "ayo:$AYO_SOURCE_RELEASE_ID" ]] || {
    echo 'Running app does not match the declared backup source release' >&2
    exit 2
  }
  "${compose[@]}" -f "$(dirname "$0")/compose.backup.yaml" config --quiet
  "${compose[@]}" build app
  backup_pid=
  backup_signal=
  cancel_backup() {
    backup_signal=$1
    if [[ -n "$backup_pid" ]]; then
      kill -s "$backup_signal" "$backup_pid" 2>/dev/null || true
    fi
  }
  trap 'cancel_backup TERM' TERM
  trap 'cancel_backup INT' INT
  trap 'cancel_backup HUP' HUP
  bash "$(dirname "$0")/backup-community.sh" \
    --source /app/instance/community.sqlite --destination "/backups/pre-release-$stamp.sqlite.enc" \
    --key-file /run/backup.key --key-id "$AYO_BACKUP_KEY_ID" --release "$AYO_SOURCE_RELEASE_ID" &
  backup_pid=$!
  if [[ -n "$backup_signal" ]]; then cancel_backup "$backup_signal"; fi
  backup_status=0
  wait "$backup_pid" || backup_status=$?
  if [[ -n "$backup_signal" ]]; then
    # A signal interrupts Bash's wait before the supervisor finishes cleanup.
    while kill -0 "$backup_pid" 2>/dev/null; do wait "$backup_pid" || true; done
    case "$backup_signal" in
      TERM) exit 143 ;;
      INT) exit 130 ;;
      HUP) exit 129 ;;
    esac
  fi
  trap - TERM INT HUP
  if ((backup_status != 0)); then exit "$backup_status"; fi
else
  existing_app=$("${compose[@]}" ps -aq app)
  if [[ -n "$existing_app" ]]; then
    echo 'First-install mode refuses an existing app container' >&2
    exit 2
  fi
fi
"${compose[@]}" up -d --build --wait
"${compose[@]}" exec -T app python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/ready').close()"
echo 'Services started. Verify public TLS, real journeys, monitoring and device checks before opening rider traffic.'
