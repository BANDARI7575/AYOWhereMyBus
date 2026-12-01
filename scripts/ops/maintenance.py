"""Run verified backups and optional operator-approved physical data retention."""
import argparse
import fcntl
import os
from pathlib import Path
import subprocess
import stat
import sys



def physical_retention(root):
    # This lock lives alongside the same store across Compose app instances.
    store = Path(os.environ['COMMUNITY_DB'])
    if not store.is_file() or store.is_symlink():
        raise ValueError('Existing regular community store required.')
    lock = os.open(store.parent / '.physical-retention.lock',
                   os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError('Invalid physical-retention lock.')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # SQLite commit/rollback occurs in the existing purge implementation.
        subprocess.run([sys.executable, str(root / 'community_storage.py'), '--purge-expired', '--apply'],
                       check=True, timeout=45, capture_output=True)
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--backup-dir', type=Path)
    mode.add_argument('--physical-only', action='store_true')
    parser.add_argument('--apply-approved-retention', action='store_true')
    args = parser.parse_args()
    if (args.physical_only or args.apply_approved_retention) and os.getenv('RETENTION_APPROVED') != '1':
        parser.error('Physical retention needs RETENTION_APPROVED=1 from the operator.')
    root = Path(__file__).resolve().parent
    if args.backup_dir is not None:
        env = dict(os.environ, AYO_BACKUP_HOST_DIR=str(args.backup_dir))
        subprocess.run([sys.executable, str(root / 'backup_policy.py'), 'run'], env=env, check=True)
    if args.physical_only or args.apply_approved_retention:
        try:
            physical_retention(root)
        except (KeyError, OSError, ValueError, subprocess.SubprocessError):
            parser.exit(1, 'Physical retention failed. Check store access, contention and service status.\n')
        print('Approved physical retention completed.')


if __name__ == '__main__':
    main()
