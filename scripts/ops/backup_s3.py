"""Bounded S3 transport for authenticated community backup ciphertext."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from scripts.ops.backup_community import BackupError, MAGIC, MAX_ARCHIVE, sha256

POLICY = 'private-no-hidden-versions-seven-days-reviewed'


@dataclass(frozen=True)
class ObjectInfo:
    digest: str
    size: int

    @property
    def key(self):
        if not re.fullmatch(r'[0-9a-f]{64}', self.digest) or not 0 < self.size <= MAX_ARCHIVE:
            raise BackupError('Invalid encrypted-object receipt.')
        return f'community/v1/{self.digest}.sqlite.enc'


class S3:
    def __init__(self, endpoint, bucket, region, credentials):
        parts = urlsplit(endpoint)
        if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or parts.path not in ('', '/')):
            raise BackupError('Backup object storage requires a dedicated HTTPS endpoint.')
        if not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', bucket):
            raise BackupError('Invalid backup bucket configuration.')
        info = credentials.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise BackupError('Object-storage credentials must be in a private file.')
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', region):
            raise BackupError('Invalid object-storage region.')
        self.bucket = bucket
        self.command = ['aws', '--endpoint-url', endpoint, '--region', region, '--output', 'json',
                        '--cli-connect-timeout', '5', '--cli-read-timeout', '15',
                        's3api']
        self.environment = {k: v for k, v in os.environ.items() if not k.startswith('AWS_')}
        if os.environ.get('AWS_CA_BUNDLE'):
            self.environment['AWS_CA_BUNDLE'] = os.environ['AWS_CA_BUNDLE']
        self.environment.update(
            AWS_SHARED_CREDENTIALS_FILE=str(credentials), AWS_CONFIG_FILE=os.devnull,
            AWS_EC2_METADATA_DISABLED='true', AWS_MAX_ATTEMPTS='1', AWS_PAGER='',
            AWS_REQUEST_CHECKSUM_CALCULATION='when_required',
        )

    def request(self, operation, item, *options):
        try:
            return subprocess.run(
                [*self.command, operation, '--bucket', self.bucket, '--key', item.key, *options],
                env=self.environment, check=False, capture_output=True, timeout=25,
            )
        except subprocess.TimeoutExpired as error:
            raise BackupError('Object storage operation timed out.') from error

    def download(self, item, destination):
        head = self.request('head-object', item)
        if head.returncode:
            raise BackupError('Could not inspect the remote encrypted archive.')
        try:
            metadata = json.loads(head.stdout)
            if metadata['ContentLength'] != item.size or not isinstance(metadata['ETag'], str):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise BackupError('Remote encrypted archive size could not be verified.') from None
        result = self.request(
            'get-object', item, '--if-match', metadata['ETag'],
            '--range', f'bytes=0-{item.size - 1}', str(destination),
        )
        if result.returncode:
            raise BackupError('Could not retrieve the remote encrypted archive.')
        with destination.open('rb') as downloaded:
            data = downloaded.read(item.size + 1)
        if len(data) != item.size or sha256(data) != item.digest:
            raise BackupError('Remote encrypted archive checksum mismatch.')
        return data

    def deliver(self, item, data, workspace):
        if not data.startswith(MAGIC) or len(data) != item.size or sha256(data) != item.digest:
            raise BackupError('Local encrypted archive header or checksum mismatch.')
        if shutil.disk_usage(workspace).free < 2 * item.size + 4 * 1024**2:
            raise BackupError('Insufficient free space for encrypted remote verification.')
        with tempfile.TemporaryDirectory(dir=workspace, prefix='.s3-ciphertext-') as scratch:
            upload = Path(scratch) / 'upload.enc'
            upload.write_bytes(data)
            fetched = Path(scratch) / 'verified.enc'
            for attempt in range(3):
                try:
                    # Always use create-only, even after a lost response. A
                    # duplicate counts only after reading back the exact bytes.
                    self.request('put-object', item, '--if-none-match', '*', '--body', str(upload))
                except BackupError:
                    pass
                try:
                    self.download(item, fetched)
                    return
                except BackupError:
                    if attempt == 2:
                        raise
                    time.sleep(1 << attempt)
