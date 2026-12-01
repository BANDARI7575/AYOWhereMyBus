"""Exercise the AWS CLI transport against an isolated HTTPS S3 protocol fixture."""
from contextlib import closing, suppress
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend import release_api
from scripts.ops.backup_community import BackupError, create_backup
from scripts.ops.backup_policy import verify
from scripts.ops.backup_s3 import S3, ObjectInfo


class Fixture(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    objects = {}
    mode = 'normal'
    conditional_requests = 0

    def log_message(self, *_):
        pass

    def respond(self, status, body=b'', *, length=None, etag=None, total=None):
        self.send_response(status)
        self.send_header('Content-Length', str(len(body) if length is None else length))
        self.send_header('Connection', 'close')
        self.close_connection = True
        if etag:
            self.send_header('ETag', etag)
        if total:
            self.send_header('Content-Range', f'bytes 0-{len(body)-1}/{total}')
        with suppress(OSError):
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

    def reject(self, status, code):
        self.respond(status, f'<Error><Code>{code}</Code></Error>'.encode())

    def authorized(self):
        if self.mode == 'denied' or not self.headers.get('Authorization', '').startswith('AWS4-HMAC-SHA256'):
            self.reject(403, 'AccessDenied')
            return False
        if self.mode == 'offline':
            self.reject(503, 'ServiceUnavailable')
            return False
        return True

    def do_PUT(self):
        if not self.authorized():
            return
        assert self.headers['If-None-Match'] == '*'
        Fixture.conditional_requests += 1
        size = int(self.headers['Content-Length'])
        data = self.rfile.read(size)
        if self.path in self.objects:
            self.reject(412, 'PreconditionFailed')
            return
        if self.mode == 'interrupted':
            with suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)
            self.close_connection = True
            return
        self.objects[self.path] = data
        if self.mode == 'lost-ack':
            with suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)
            self.close_connection = True
            return
        self.respond(200, etag='"opaque-fixture-etag"')

    def do_HEAD(self):
        if self.authorized():
            data = self.objects.get(self.path)
            self.respond(200, length=len(data), etag='"opaque-fixture-etag"') if data else self.respond(404)

    def do_GET(self):
        if not self.authorized():
            return
        data = self.objects.get(self.path)
        if data is None:
            self.reject(404, 'NoSuchKey')
            return
        assert self.headers['Range'] == f'bytes=0-{len(data)-1}'
        assert self.headers['If-Match'] == '"opaque-fixture-etag"'
        if self.mode == 'corrupt':
            data = bytes([data[0]^1])+data[1:]
        self.respond(206, data, etag='"opaque-fixture-etag"', total=len(data))


def main():
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        config = root/'loopback.cnf'
        config.write_text('[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n'
                          '[dn]\nCN=localhost\n[ext]\nsubjectAltName=IP:127.0.0.1\n')
        ca, tls_key = root/'ca.pem', root/'tls-key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                        '-config',str(config),'-out',str(ca),'-keyout',str(tls_key)],
                       check=True, capture_output=True)
        credentials = root/'credentials'
        credentials.write_text('[default]\naws_access_key_id = fixture-access-id\n'
                               'aws_secret_access_key = fixture-secret-for-loopback-only\n')
        credentials.chmod(0o600)
        key = Fernet.generate_key()
        cipher = Fernet(key)
        keyfile = root/'fixture-backup.key'
        keyfile.write_bytes(key)
        keyfile.chmod(0o600)
        source = root/'community.sqlite'
        archive = root/'community.enc'
        with patch.object(release_api,'DB',str(source)), release_api.db() as c:
            c.execute("INSERT INTO reports(text) VALUES('Synthetic remote recovery record')")
        create_backup(source,archive,cipher,'fixture-release','fixture',time.monotonic()+5)
        original = archive.read_bytes()
        item = ObjectInfo(hashlib.sha256(original).hexdigest(),len(original))

        with ThreadingHTTPServer(('127.0.0.1',0),Fixture) as server:
            ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_context.load_cert_chain(ca,tls_key)
            server.socket = ssl_context.wrap_socket(server.socket,server_side=True)
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            endpoint = f'https://127.0.0.1:{server.server_port}'
            try:
                with patch.dict(os.environ, {'AWS_CA_BUNDLE':str(ca)}):
                    client = S3(endpoint,'fixture-bucket','us-east-1',credentials)
                    recovered = root/'recovered.enc'
                    for mode in ('interrupted','offline','denied'):
                        Fixture.mode=mode
                        try:
                            client.deliver(item,original,root)
                        except BackupError:
                            pass
                        else:
                            raise AssertionError(f'Expected failed delivery for {mode}')
                        assert archive.read_bytes()==original
                    Fixture.mode='lost-ack'
                    client.deliver(item,original,root)
                    Fixture.mode='normal'
                    client.deliver(item,original,root)
                    assert len(Fixture.objects)==1 and Fixture.conditional_requests>=2
                    Fixture.mode='corrupt'
                    try:
                        client.download(item,recovered)
                    except BackupError as error:
                        assert 'checksum' in str(error)
                    else:
                        raise AssertionError('Corrupt ciphertext readback succeeded.')
                    Fixture.mode='normal'
                    data=client.download(item,recovered)
                    verify(data,{'fixture':cipher},time.time())
                    retrieved = root/'operator-retrieved.enc'
                    env = dict(
                        os.environ, AYO_BACKUP_HOST_DIR=str(root), AYO_BACKUP_KEY_FILE=str(keyfile),
                        AYO_BACKUP_KEY_ID='fixture', AYO_BACKUP_S3_ENDPOINT=endpoint,
                        AYO_BACKUP_S3_REGION='us-east-1', AYO_BACKUP_S3_BUCKET='fixture-bucket',
                        AYO_BACKUP_S3_CREDENTIALS=str(credentials),
                    )
                    subprocess.run([sys.executable,'scripts/ops/backup_policy.py','retrieve',
                                    '--digest',item.digest,'--bytes',str(item.size),
                                    '--destination',str(retrieved)],env=env,check=True,capture_output=True)
                    assert recovered.read_bytes() == retrieved.read_bytes() == original
                    restored=root/'isolated'/'community.sqlite'
                    subprocess.run([sys.executable,'scripts/ops/restore_backup.py','--source',str(retrieved),
                                    '--destination',str(restored),'--release','fixture-release'],
                                   env=dict(os.environ,BACKUP_ENCRYPTION_KEY=key.decode()),
                                   check=True,capture_output=True)
                    with closing(sqlite3.connect(restored)) as c:
                        assert c.execute('SELECT text FROM reports').fetchone()==('Synthetic remote recovery record',)
                    assert archive.read_bytes()==original
                with patch.dict(os.environ, {'AWS_CA_BUNDLE':os.devnull}):
                    untrusted = S3(endpoint,'fixture-bucket','us-east-1',credentials)
                    assert untrusted.request('head-object',item).returncode != 0
            finally:
                server.shutdown()
                worker.join()
        print('HTTPS fixture passed: denied, unavailable, interrupted, lost acknowledgement, duplicate, corrupt, trusted TLS, rejected trust, verified restore.')


if __name__=='__main__':
    main()
