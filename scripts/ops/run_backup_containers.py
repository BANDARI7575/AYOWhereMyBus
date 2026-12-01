"""Run and supervise the two containers that create one community backup."""
import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time
import uuid

DEPLOY = Path(__file__).resolve().parents[2] / 'deploy'
OWNER_LABEL = 'local.ayo.backup.invocation'
READY = '/tmp/community-wal-ready'


class JobError(Exception):
    """An operator-safe backup job failure."""


class BackupJob:
    def __init__(self):
        self.token = uuid.uuid4().hex
        self.keeper = f'ayo-backup-{self.token}-wal'
        self.backup = f'ayo-backup-{self.token}-snapshot'
        self.owned = []
        self.cancelled = None
        self.compose = [
            'compose', '-f', str(DEPLOY / 'compose.yaml'),
            '-f', str(DEPLOY / 'compose.backup.yaml'),
        ]

    def cancel(self, signum, _frame):
        if self.cancelled is None:
            self.cancelled = signum

    def check_cancelled(self):
        if self.cancelled is not None:
            raise JobError('Backup cancelled.')

    def docker(self, *args, timeout=5, creating=False, cleanup=False):
        def kill_client(child):
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        if not cleanup:
            self.check_cancelled()
        deadline = time.monotonic() + timeout
        with subprocess.Popen(
            ['docker', *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, start_new_session=True,
        ) as child:
            while True:
                if self.cancelled is not None and not cleanup:
                    if creating:
                        # Let Compose finish creating/starting the named container
                        # so cleanup cannot race a still-running create request.
                        deadline = min(deadline, time.monotonic() + 5)
                        creating = False
                        cleanup = True
                    else:
                        kill_client(child)
                        raise JobError('Backup cancelled.')
                if time.monotonic() >= deadline:
                    kill_client(child)
                    raise JobError('Docker command timed out.')
                try:
                    stdout, stderr = child.communicate(timeout=0.1)
                    return child.returncode, stdout, stderr
                except subprocess.TimeoutExpired:
                    continue

    def launch(self, name, service, *args):
        self.check_cancelled()
        self.owned.append(name)
        status, _, _ = self.docker(
            *self.compose, 'run', '-d', '--no-deps', '-T', '--name', name,
            '--label', f'{OWNER_LABEL}={self.token}', service, *args,
            timeout=25, creating=True,
        )
        self.check_cancelled()
        if status:
            raise JobError(f'Could not start the {service} container.')

    def state(self, name, *, cleanup=False):
        status, out, error = self.docker(
            'container', 'inspect', '--format',
            '{{index .Config.Labels "' + OWNER_LABEL + '"}} {{.Id}} {{json .State}}',
            name, cleanup=cleanup,
        )
        if status:
            if 'No such container' in error or 'No such object' in error:
                return None
            raise JobError('Docker container status could not be verified.')
        owner, container_id, state = out.strip().split(' ', 2)
        if owner != self.token:
            raise JobError('Docker container ownership could not be verified.')
        return {**json.loads(state), 'Id': container_id}

    def require_keeper(self):
        state = self.state(self.keeper)
        if not state or not state['Running']:
            raise JobError('SQLite WAL coordinator exited unexpectedly.')

    def run(self, args):
        self.launch(self.keeper, 'backup-wal')
        deadline = time.monotonic() + 15
        while True:
            self.require_keeper()
            status, _, _ = self.docker('exec', self.keeper, 'test', '-f', READY)
            if status == 0:
                break
            if time.monotonic() >= deadline:
                raise JobError('SQLite WAL coordination did not become ready.')
            time.sleep(0.1)

        self.launch(self.backup, 'backup', *args)
        deadline = time.monotonic() + 105
        while True:
            self.require_keeper()
            state = self.state(self.backup)
            if state is None:
                raise JobError('The backup container disappeared.')
            if state['Status'] in ('exited', 'dead'):
                if state['ExitCode'] != 0:
                    raise JobError('The backup container failed. Service replacement was blocked.')
                break
            if time.monotonic() >= deadline:
                raise JobError('The backup container did not exit before the deadline.')
            time.sleep(0.1)

        status, out, _ = self.docker('logs', self.backup)
        self.require_keeper()
        if status or not any(line.startswith('Verified encrypted archive: ') for line in out.splitlines()):
            raise JobError('The backup container did not report a verified archive.')
        return out

    def cleanup(self):
        clean = True
        for name in reversed(self.owned):
            try:
                state = self.state(name, cleanup=True)
                if state is None:
                    continue
                if state['Running']:
                    try:
                        self.docker('stop', '-t', '3', state['Id'], timeout=6, cleanup=True)
                    except JobError:
                        pass  # Force removal below if graceful termination failed.
                status, _, _ = self.docker('rm', '-f', state['Id'], timeout=5, cleanup=True)
                if status and self.state(name, cleanup=True) is not None:
                    clean = False
            except (OSError, ValueError, JobError):
                clean = False
        return clean



def lock_invocation(directory=None):
    directory = directory or os.environ.get('AYO_BACKUP_HOST_DIR')
    if not directory:
        return None  # Compose independently requires the protected host path.
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise JobError('Backup directory must be private and owned by the backup operator.')
        fd = os.open('.backup-invocation.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                     mode=0o600, dir_fd=directory_fd)
    finally:
        os.close(directory_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise JobError('Invalid private backup invocation lock.')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JobError('Another backup invocation is active.') from None
        return fd
    except BaseException:
        os.close(fd)
        raise


def main(args):
    job = BackupJob()
    handled = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    for signum in handled:
        signal.signal(signum, job.cancel)
    output = None
    lock = None
    try:
        lock = lock_invocation()
        output = job.run(args)
    except JobError as error:
        if job.cancelled is None:
            print(error, file=sys.stderr)
    except (OSError, ValueError):
        if job.cancelled is None:
            print('Could not communicate with Docker for the backup.', file=sys.stderr)
    finally:
        try:
            clean = job.cleanup()
        finally:
            if lock is not None:
                os.close(lock)

    if not clean:
        print(f'Docker cleanup could not be confirmed for backup invocation {job.token}.', file=sys.stderr)
    # Decide the final outcome once cleanup is complete. A later signal has
    # no active job left to cancel.
    signal.pthread_sigmask(signal.SIG_BLOCK, handled)
    for pending in signal.sigpending().intersection(handled):
        job.cancel(pending, None)
    if job.cancelled is not None:
        print('Backup cancelled. Any verified archive already published was preserved.', file=sys.stderr)
        return 128 + job.cancelled
    if output is None or not clean:
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
