"""Authenticate/decrypt an encrypted backup into a NEW path; never overwrites a database."""
import argparse
import os
from pathlib import Path
import sqlite3

from cryptography.fernet import Fernet

from backup_community import BackupError, MAX_ARCHIVE, decode_archive, secret_cipher


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--key-file', type=Path)
    args = parser.parse_args()
    try:
        if os.path.lexists(args.destination):
            raise BackupError('Choose a new destination; active databases cannot be overwritten.')
        if args.key_file is not None:
            cipher = secret_cipher(args.key_file)
        else:
            key = os.getenv('BACKUP_ENCRYPTION_KEY')
            if not key:
                raise BackupError('A backup key file or BACKUP_ENCRYPTION_KEY is required.')
            cipher = Fernet(key.encode())
        with args.source.open('rb') as source:
            token = source.read(MAX_ARCHIVE + 1)
        if len(token) > MAX_ARCHIVE:
            raise BackupError('Backup exceeds the reviewed local restore memory profile.')
        _, plain = decode_archive(token, cipher)
        args.destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(args.destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as target:
            target.write(plain)
    except BackupError as error:
        parser.exit(1, f'{error}\n')
    except (OSError, ValueError, sqlite3.Error):
        parser.exit(1, 'Restore failed during key, database or filesystem validation.\n')
    print('Authenticated backup restored to new destination. No active state was switched.')


if __name__ == '__main__':
    main()
