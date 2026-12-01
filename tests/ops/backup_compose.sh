#!/bin/bash
set -euo pipefail
# Run from the checkout root on a disposable Docker test host.
# Only dedicated synthetic state is mounted. The proxy is never started.
scratch=$(mktemp -d "${TMPDIR:-/tmp}/ayo-backup-qa.XXXXXXXX")
suffix=$(basename "$scratch" | tr -cd '[:alnum:]' | tr '[:upper:]' '[:lower:]')
project="ayo-2b-test-$suffix"
export COMPOSE_PROJECT_NAME="$project"
state="${project}_state"
writer="$project-writer"
export AYO_RELEASE_ID=$(printf '%s' "$suffix" | cksum | awk '{printf "%016x",$1}')
export AYO_DOMAIN=ayo-backup-test.invalid TLS_EMAIL=operator@example.invalid
export CADDY_IMAGE=caddy:unused
export AYO_ENV_FILE="$scratch/unused.env" AYO_SECRET_DIR="$scratch"
export AYO_BACKUP_HOST_DIR="$scratch/output" AYO_BACKUP_KEY_FILE="$scratch/synthetic-key"
touch "$AYO_ENV_FILE"
mkdir -m 700 "$AYO_BACKUP_HOST_DIR"
touch "$AYO_BACKUP_KEY_FILE"
chmod 600 "$AYO_BACKUP_KEY_FILE"
docker build -t "ayo:$AYO_RELEASE_ID" .
docker volume create --label "com.docker.compose.project=$project" --label com.docker.compose.volume=state "$state"
trap 'docker stop "$writer" >/dev/null 2>&1 || true; printf "Synthetic test resources: %s and %s\n" "$scratch" "$state"' EXIT
docker run --rm --network none --user 0:0 -v "$state:/app/instance" -v "$AYO_BACKUP_HOST_DIR:/backups" -v "$AYO_BACKUP_KEY_FILE:/run/backup.key" --entrypoint python "ayo:$AYO_RELEASE_ID" -c 'import os; from cryptography.fernet import Fernet; from pathlib import Path; Path("/run/backup.key").write_bytes(Fernet.generate_key()); [os.chown(p,10001,10001) for p in ("/app/instance","/backups","/run/backup.key")]'
docker run -d --name "$writer" --network none -v "$state:/app/instance" --entrypoint python "ayo:$AYO_RELEASE_ID" -c '
import signal,sqlite3,sys,time
from contextlib import closing
from backend.release_api import db
with db() as c: c.execute("INSERT INTO reports(text) VALUES (?)", ("Synthetic fixture",))
signal.signal(signal.SIGTERM,lambda *_: sys.exit(0))
with closing(sqlite3.connect("/app/instance/community.sqlite")) as c:
 c.execute("PRAGMA wal_autocheckpoint=0")
 while True:
  with c:
   c.executemany("INSERT INTO reports(text) VALUES (?)",[("Synthetic WAL batch",)]*10)
  time.sleep(.01)
'
for attempt in {1..20}; do
  if docker exec "$writer" test -s /app/instance/community.sqlite-wal; then
    break
  fi
  sleep 1
done
docker exec "$writer" test -s /app/instance/community.sqlite-wal
docker exec "$writer" test -s /app/instance/community.sqlite-shm
args=(-p "$project" -f deploy/compose.yaml -f deploy/compose.backup.yaml)
docker compose "${args[@]}" config --quiet
bash deploy/backup-community.sh --source /app/instance/community.sqlite --destination /backups/community.enc --key-file /run/backup.key --key-id synthetic --release "$AYO_RELEASE_ID"
docker compose "${args[@]}" run --rm --no-deps -T --entrypoint python backup -c '
import os,sqlite3
from pathlib import Path
from contextlib import closing
from scripts.ops.backup_community import decode_archive,secret_cipher
assert os.getuid()==10001
status=Path("/proc/self/status").read_text()
assert "NoNewPrivs:\t1" in status and "CapEff:\t0000000000000000" in status
mounts=Path("/proc/mounts").read_text().splitlines()
for path in ("/","/app/instance","/run/backup.key","/backups"):
 row=next(x.split() for x in mounts if x.split()[1]==path)
 assert ("rw" if path=="/backups" else "ro") in row[3].split(",")
manifest,data=decode_archive(Path("/backups/community.enc").read_bytes(),secret_cipher(Path("/run/backup.key")))
with closing(sqlite3.connect(":memory:")) as c:
 c.deserialize(data)
 n=c.execute("SELECT count(*) FROM reports WHERE text=?",("Synthetic WAL batch",)).fetchone()[0]
 assert n>0 and n%10==0
assert {p.name for p in Path("/backups").iterdir()}=={"community.enc",".backup-invocation.lock"}
print("Verified UID, permissions, mounts, and standalone archive.",n,"committed WAL rows in full batches.")
'

# Stop the last connection cleanly, then repeat backups with no app, worker or sidecars.
docker stop "$writer"
for round in 1 2 3; do
  docker run --rm --network none -v "$state:/app/instance:ro" --entrypoint sh "ayo:$AYO_RELEASE_ID" \
    -c 'test ! -e /app/instance/community.sqlite-wal && test ! -e /app/instance/community.sqlite-shm'
  bash deploy/backup-community.sh --source /app/instance/community.sqlite \
    --destination "/backups/stopped-$round.enc" --key-file /run/backup.key \
    --key-id synthetic --release "$AYO_RELEASE_ID"
done
docker compose "${args[@]}" run --rm --no-deps -T --entrypoint python backup -c '
import sqlite3
from contextlib import closing
from pathlib import Path
from scripts.ops.backup_community import decode_archive, secret_cipher
cipher = secret_cipher(Path("/run/backup.key"))
def count(path):
 _, data = decode_archive(path.read_bytes(), cipher)
 with closing(sqlite3.connect(":memory:")) as c:
  c.deserialize(data)
  return c.execute("SELECT count(*) FROM reports").fetchone()[0]
stopped = [count(p) for p in Path("/backups").glob("stopped-*.enc")]
assert len(stopped) == 3 and len(set(stopped)) == 1
assert stopped[0] >= count(Path("/backups/community.enc"))
assert (stopped[0] - 1) % 10 == 0
print("Three stopped-volume restores recovered", stopped[0], "synthetic rows each.")
'

# Use the same non-root command as the daily purge, only on this fixture volume.
docker run --rm --network none -v "$state:/app/instance" --entrypoint python "ayo:$AYO_RELEASE_ID" -c '
import time
from backend.release_api import db
with db() as c:
 c.execute("INSERT INTO reports(id,text,expires) VALUES(90001,?,?)",("Synthetic old report",int(time.time())-8*86400))
'
if docker run --rm --network none -v "$state:/app/instance" --entrypoint python \
    -e COMMUNITY_DB=/app/instance/community.sqlite -e RETENTION_APPROVED=0 \
    "ayo:$AYO_RELEASE_ID" scripts/ops/maintenance.py --physical-only; then
  echo 'Unapproved physical retention succeeded' >&2
  exit 1
fi
docker run --rm --network none -v "$state:/app/instance" --entrypoint python \
  -e COMMUNITY_DB=/app/instance/community.sqlite -e RETENTION_APPROVED=1 \
  "ayo:$AYO_RELEASE_ID" scripts/ops/maintenance.py --physical-only
docker run --rm --network none -v "$state:/app/instance" --entrypoint python "ayo:$AYO_RELEASE_ID" -c '
from backend.release_api import db
with db() as c:
 assert c.execute("SELECT count(*) FROM reports WHERE id=90001").fetchone()[0]==0
 assert c.execute("SELECT count(*) FROM reports").fetchone()[0]>0
'
