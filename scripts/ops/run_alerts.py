"""One local worker per persistent store. Sends only explicitly opted-in Web Push."""
import fcntl
import logging
import os
import signal
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from backend.provider_config import validate_provider_configuration
if os.getenv('AYO_ENV') == 'production':
    validate_provider_configuration(walking=False)
from backend.release_api import db,schedule,realtime,DB
from backend.services.push_service import tick,validate_configuration

stopping = False


def request_stop(_signum, _frame):
    global stopping
    stopping = True


def stop_requested():
    return stopping


signal.signal(signal.SIGTERM, request_stop)
signal.signal(signal.SIGINT, request_stop)
os.umask(0o077)
validate_configuration()
lock_path=Path(DB).parent/'alerts-worker.lock'
lock_path.parent.mkdir(parents=True,exist_ok=True)
with lock_path.open('w') as lock:
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise SystemExit('An alert worker already owns this store')
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    while not stopping:
        try:logging.info('arrival_worker sent=%d',tick(db,schedule,realtime,stop_requested=stop_requested))
        except Exception as error:logging.error('arrival_worker failure=%s',type(error).__name__)
        for _ in range(30):
            if stopping:
                break
            time.sleep(1)
    with db() as connection:
        connection.execute("DELETE FROM worker_status WHERE name='push'")
    logging.info('arrival_worker stopped')
