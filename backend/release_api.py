"""Integrated rider APIs, persistent moderation and bounded request budgets."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import threading
import copy
from pathlib import Path
from contextlib import suppress
from backend.paths import PROJECT_ROOT
from backend.services.alert_service import snapshot as alert_snapshot
from backend.services.community_service import (
    CATEGORIES, EFFECTIVE_REPORT_EXPIRY_SQL, NEARBY_BODY_LIMIT, PUBLIC_REPORT_ACTIVE_SQL,
    REPORT_LIFETIME_SECONDS, nearby_stop_ids, report_integer,
)
from backend.services.moderation_service import install_admin, load_moderator_credentials, moderation_configured, moderator_identity
from flask import request, jsonify
from backend.services.transit_engine import ClosingConnection, JOURNEY_FRESHNESS_SECONDS, JOURNEY_HORIZON_SECONDS, Schedule, TZ
from backend.services.realtime_service import Realtime
from datetime import datetime, timezone

schedule=Schedule(); realtime=Realtime()
DB=os.getenv('COMMUNITY_DB',str(PROJECT_ROOT/'instance/community.sqlite'))
_privacy_key = os.getenv('PRIVACY_KEY', '').encode() or secrets.token_bytes(32)
_journey_slots = threading.BoundedSemaphore(2)
_journey_cache={}
_journey_cache_lock=threading.Lock()
_db_lock=threading.Lock()
_db_initialized=set()
# Drive the lookup from the selected stops, even if most stored reports are approved.
NEARBY_REPORTS_QUERY = f"""
    SELECT r.id, r.stop_id, r.category, r.text, r.created, {EFFECTIVE_REPORT_EXPIRY_SQL} AS expires
    FROM json_each(:stop_ids) AS selected
    CROSS JOIN reports AS r INDEXED BY reports_approved_stop_expiry
    WHERE r.stop_id = selected.value AND r.state = 'approved' AND {PUBLIC_REPORT_ACTIVE_SQL}
    ORDER BY r.created DESC, r.id DESC
"""

def db():
    Path(DB).parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    c=sqlite3.connect(DB,timeout=10,factory=ClosingConnection)
    try:
        c.row_factory=sqlite3.Row
        os.chmod(DB, 0o600)
        with _db_lock:
            inode=Path(DB).stat().st_ino
            if (DB,inode) not in _db_initialized:
                c.execute('PRAGMA journal_mode=WAL')
                c.execute('BEGIN IMMEDIATE')
                schema="""CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY,stop_id TEXT,text TEXT,state TEXT DEFAULT 'pending',created INTEGER,expires INTEGER);
            CREATE TABLE IF NOT EXISTS votes(report_id INTEGER,voter TEXT,value INTEGER,PRIMARY KEY(report_id,voter));
            CREATE TABLE IF NOT EXISTS limits(identity TEXT,bucket INTEGER,kind TEXT,count INTEGER,PRIMARY KEY(identity,bucket,kind));
            CREATE TABLE IF NOT EXISTS moderation_audit(report_id INTEGER,state TEXT,at INTEGER);
            CREATE TABLE IF NOT EXISTS report_flags(report_id INTEGER,identity TEXT,reason TEXT,created INTEGER,PRIMARY KEY(report_id,identity));
            CREATE TABLE IF NOT EXISTS push_watches(id INTEGER PRIMARY KEY,target TEXT UNIQUE,owner TEXT,payload TEXT,created INTEGER,expires INTEGER);
            CREATE TABLE IF NOT EXISTS push_deliveries(watch_id INTEGER,trip_key TEXT,attempted INTEGER,attempts INTEGER,state TEXT,PRIMARY KEY(watch_id,trip_key));
            CREATE TABLE IF NOT EXISTS worker_status(name TEXT PRIMARY KEY,heartbeat INTEGER);
            CREATE INDEX IF NOT EXISTS reports_review ON reports(state,id);
            CREATE INDEX IF NOT EXISTS reports_expiry ON reports(expires);"""
                for statement in schema.split(';'):
                    if statement.strip():c.execute(statement)
                report_columns={r[1] for r in c.execute('PRAGMA table_info(reports)')}
                if 'category' not in report_columns:
                    c.execute("ALTER TABLE reports ADD COLUMN category TEXT NOT NULL DEFAULT 'other'")
                c.execute('CREATE INDEX IF NOT EXISTS reports_stop_category_expiry ON reports(stop_id,category,expires)')
                c.execute("CREATE INDEX IF NOT EXISTS reports_approved_stop_expiry ON reports(stop_id,expires) WHERE state='approved'")
                fields={r[1] for r in c.execute('PRAGMA table_info(moderation_audit)')}
                for name in ['actor','reason']:
                    if name not in fields:c.execute('ALTER TABLE moderation_audit ADD COLUMN '+name+" TEXT DEFAULT ''")
                c.commit();_db_initialized.add((DB,inode))
        c.execute('PRAGMA foreign_keys=ON')
    except BaseException:
        # Before return, the caller's connection context cannot clean up.
        with suppress(Exception):
            c.rollback()
        with suppress(Exception):
            c.close()
        raise
    return c

def install(app):
    from backend.services.geocoding_service import install_geocoding
    install_geocoding(app, db)
    from backend.services.walking_service import install_walking
    install_walking(app, schedule, db)
    production=os.getenv('AYO_ENV')=='production'
    load_moderator_credentials(production=production)
    if production:
        if len(os.getenv('PRIVACY_KEY',''))<32 or 'replace-with' in os.getenv('PRIVACY_KEY',''):
            raise RuntimeError('PRIVACY_KEY must be a production secret of at least 32 characters')
        app.config['TRUSTED_HOSTS'] = [h.strip() for h in os.environ['ALLOWED_HOSTS'].split(',') if h.strip()]
        if not app.config['TRUSTED_HOSTS']: raise RuntimeError('ALLOWED_HOSTS must not be empty')
    if production:
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',os.getenv('SUPPORT_EMAIL','')):raise RuntimeError('SUPPORT_EMAIL must be the real public operator contact')
        if os.getenv('RETENTION_APPROVED')!='1':raise RuntimeError('Approve the retention policy and set RETENTION_APPROVED=1')
        from backend.services.push_service import validate_configuration
        validate_configuration()
        from cryptography.fernet import Fernet
        Fernet(os.environ['BACKUP_ENCRYPTION_KEY'].encode())
    app.config['AYO_PRODUCTION']=production
    hops=int(os.getenv('PROXY_HOPS','0'))
    if hops not in (0,1): raise RuntimeError('PROXY_HOPS must be 0 or 1')
    if hops:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app=ProxyFix(app.wsgi_app,x_for=1,x_proto=1,x_host=0,x_port=0,x_prefix=0)
    # Captured once per process, so health checks distinguish a running old
    # backend from static files that Flask reads fresh on every request.
    app.config['AYO_STARTED_AT'] = datetime.now(timezone.utc).isoformat()
    app.config['AYO_PLANNER_API_VERSION'] = 1
    root = PROJECT_ROOT
    revision=hashlib.sha256()
    inputs=list(root.glob('*.py'))+list((root/'backend').rglob('*.py'))+[root/'requirements.lock']+list((root/'templates').glob('*.html'))+list((root/'static').rglob('*'))
    for path in sorted(p for p in inputs if p.is_file() and '.backup.' not in p.name and p.name!='.DS_Store'):
        revision.update(str(path.relative_to(root)).encode()+b'\0'+hashlib.sha256(path.read_bytes()).digest())
    app.config['AYO_SOURCE_REVISION']=revision.hexdigest()[:12]
    app.config['MAX_CONTENT_LENGTH']=4096
    @app.before_request
    def protect():
        if not request.path.startswith('/api/'): return
        if request.path in ['/api/health','/api/ready']: return
        if production and not request.is_secure: return jsonify(message='HTTPS is required'),400
        if request.endpoint == 'nearby_reports':
            request.max_content_length = NEARBY_BODY_LIMIT
        if request.method=='POST' and (request.headers.get('Sec-Fetch-Site')=='cross-site' or (request.headers.get('Origin') and request.headers['Origin'].rstrip('/')!=request.host_url.rstrip('/'))):
            return jsonify(message='Cross-origin writes are blocked'),403
        if request.method=='POST':
            try:
                payload = request.get_json(silent=True)
            except RecursionError:
                payload = None
            if not isinstance(payload, dict):
                return jsonify(message='Expected a JSON object'),400
        kind='write' if request.method=='POST' and request.endpoint!='nearby_reports' else 'read'; bucket=int(time.time()//60)
        identity=hmac.new(_privacy_key,(str(bucket//1440)+':'+(request.remote_addr or '')).encode(),hashlib.sha256).hexdigest()
        with db() as c:
            c.execute("DELETE FROM limits WHERE (kind IN ('read','write','journey') AND bucket<?) OR (kind IN ('report','vote','flag','push') AND bucket<?)",(bucket-2,bucket//60-2))
            c.execute('INSERT INTO limits VALUES(?,?,?,1) ON CONFLICT(identity,bucket,kind) DO UPDATE SET count=count+1',(identity,bucket,kind))
            count=c.execute('SELECT count FROM limits WHERE identity=? AND bucket=? AND kind=?',(identity,bucket,kind)).fetchone()[0]
        if count>(12 if kind=='write' else 120): return jsonify(message='Too many requests. Try again shortly.'),429,{'Retry-After':'60'}
        limited_kind = 'journey' if (request.path=='/api/journeys' or request.path=='/api/agent/tools' and (request.get_json(silent=True) or {}).get('name')=='plan_journey') else 'report' if request.path=='/api/winter/reports' and request.method=='POST' else 'vote' if request.path.endswith('/vote') and request.method=='POST' else 'flag' if request.path.endswith('/flag') and request.method=='POST' else 'push' if request.path=='/api/push/subscribe' and request.method=='POST' else None
        if limited_kind:
            span=60 if limited_kind=='journey' else 3600
            slot=int(time.time()//span); maximum={'journey':8,'report':3,'vote':30,'flag':4,'push':6}[limited_kind]
            with db() as c:
                c.execute('INSERT INTO limits VALUES(?,?,?,1) ON CONFLICT(identity,bucket,kind) DO UPDATE SET count=count+1',(identity,slot,limited_kind))
                amount=c.execute('SELECT count FROM limits WHERE identity=? AND bucket=? AND kind=?',(identity,slot,limited_kind)).fetchone()[0]
            if amount>maximum: return jsonify(message='Search or submission limit reached. Try again later.'),429,{'Retry-After':str(span)}
    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='strict-origin-when-cross-origin'
        response.headers['Permissions-Policy']='geolocation=(self), microphone=(self), camera=()'
        response.headers['X-Frame-Options']='DENY'
        response.headers['X-AYO-Revision'] = app.config['AYO_SOURCE_REVISION']
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data: https://tile.openstreetmap.org https://*.tile.openstreetmap.org; connect-src 'self' https://api.open-meteo.com; media-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        if request.is_secure: response.headers['Strict-Transport-Security']='max-age=31536000'
        if request.path.startswith('/api/') and not (request.endpoint == 'walking_map_tile' and response.status_code == 200):
            response.headers['Cache-Control']='no-store'
        return response
    @app.errorhandler(ValueError)
    def invalid(error): return jsonify(message=str(error)),400
    @app.errorhandler(OSError)
    @app.errorhandler(sqlite3.OperationalError)
    def unavailable(error):
        app.logger.error('Database unavailable: %s',error)
        return jsonify(message='Transit data is temporarily unavailable. Please try again later.'),503
    @app.get('/api/ready')
    def ready():
        try:
            with schedule.connect() as c:
                tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'stops','stop_times','trips','routes','calendar_dates','transfers','frequencies'}<=tables:
                    raise ValueError('Incomplete schedule index')
            active=bool(schedule.services(datetime.now(TZ).date()))
            with db() as c: c.execute('SELECT 1 FROM reports LIMIT 1').fetchall()
            with db() as c:worker=c.execute("SELECT heartbeat FROM worker_status WHERE name='push'").fetchone()
            worker_ok=bool(worker and -60<=time.time()-worker[0]<=90)
            ok=active and (not production or worker_ok)
            return jsonify(background_worker_healthy=worker_ok,status='ready' if ok else 'not_ready',schedule_active_today=active,
                           moderation_configured=moderation_configured(),source_revision=app.config['AYO_SOURCE_REVISION']),200 if ok else 503
        except (sqlite3.Error,OSError,ValueError):
            return jsonify(status='not_ready',message='Schedule or persistent storage unavailable'),503
    @app.get('/api/stops/search')
    def search():
        q=request.args.get('q','').strip()
        if not 2<=len(q)<=80: raise ValueError('Enter 2–80 characters')
        return jsonify(stops=schedule.stops(q))
    @app.get('/api/stops/<stop_id>/departures')
    def departures(stop_id):
        if not stop_id.isdigit() or len(stop_id)>12: raise ValueError('Invalid stop ID')
        rows,status=realtime.apply(schedule.departures(stop_id))
        limit=request.args.get('limit','30')
        if limit not in {'30','200'}:raise ValueError('Choose a supported departure limit')
        cached=realtime.cache.get('updates')
        feed=cached[1] if cached else None
        return jsonify(departures=rows[:int(limit)],total_departures=len(rows),truncated=len(rows)>int(limit),realtime_status=status,feed_timestamp=int(feed.header.timestamp) if feed and feed.header.timestamp else None,retrieved_at=int(time.time()),timezone=str(TZ),message='Scheduled times are not predictions. No departures may mean no covered service.')
    @app.get('/api/routes/<route>/shape')
    def shape(route):
        if len(route)>20 or not all(x.isalnum() or x in '-_' for x in route): raise ValueError('Invalid route')
        return jsonify(shapes=schedule.shape(route))
    @app.get('/api/journeys')
    def journeys():
        if 'arrive_by' in request.args:
            return jsonify(code='arrive_by_unsupported', message='Arrive By is not supported'),400
        supported = {'from', 'to', 'walking', 'choice', 'depart_at'}
        if request.args.keys() - supported or any(len(values) != 1 for _, values in request.args.lists()):
            raise ValueError('Unexpected or conflicting journey parameters')
        requested_at = time.time()
        origin,destination=request.args.get('from',''),request.args.get('to','')
        walking=request.args.get('walking','0')
        if walking not in ('0','1'):raise ValueError('Choose whether to include estimated walking connections')
        if not origin or not destination or len(origin)>128 or len(destination)>128:raise ValueError('Choose an origin and destination from the suggestions')
        try:choice=int(request.args.get('choice','0'))
        except ValueError:raise ValueError('Invalid journey choice')
        if not 0<=choice<=2:raise ValueError('Invalid journey choice')
        depart_at=request.args.get('depart_at')
        departure=None
        if depart_at is not None:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:[0-5]\d)',depart_at):
                raise ValueError('Invalid departure time')
            try:departure=datetime.fromisoformat(depart_at)
            except ValueError:raise ValueError('Invalid departure time')
            if departure.tzinfo is None or not 0<=departure.timestamp()-requested_at<=31*86400:raise ValueError('Choose a timezone-aware departure within the next 31 days')
        try:
            stamp=Path(schedule.database).stat()
        except OSError:
            return jsonify(code='timetable_unavailable', message='The timetable is unavailable'),503
        search_at = departure or datetime.fromtimestamp(requested_at,TZ)
        start_day = search_at.astimezone(TZ).strftime('%Y%m%d')
        end_day = datetime.fromtimestamp(search_at.timestamp()+JOURNEY_HORIZON_SECONDS,TZ).strftime('%Y%m%d')
        key=(schedule.database,stamp.st_ino,stamp.st_mtime_ns,origin,destination,walking,depart_at,choice,start_day,end_day)
        with _journey_cache_lock:
            cached=_journey_cache.get(key)
            if cached and time.monotonic()-cached[0]<20 and (cached[1].get('valid_until') is None or cached[1]['valid_until']>time.time()):
                return jsonify(copy.deepcopy(cached[1]))
        if not _journey_slots.acquire(blocking=False): return jsonify(code='planner_busy', message='Journey planner is busy. Try again shortly.'),503,{'Retry-After':'3'}
        try:
            options={'allow_walks':walking=='1', 'now':search_at}
            if choice:options['choice']=choice
            result=schedule.itinerary(origin,destination,**options)
            if not any(leg['type']=='bus' for leg in result['legs']):
                first, last = schedule.timetable_coverage()
                if not first or not last or not first<=start_day<=last or (not result['legs'] and end_day>last):
                    return jsonify(code='timetable_outside_coverage', message='The installed timetable does not cover the search window',
                                   coverage_start=first, coverage_end=last),503
            if departure:
                result['requested_departure_at']=int(departure.timestamp())
                result['requested_at']=int(requested_at)
                if result['legs']:
                    latest = result['latest_start_at']
                    fresh_until = int(requested_at)+JOURNEY_FRESHNESS_SECONDS
                    result['valid_until'] = fresh_until if latest is None else min(latest,fresh_until)
            if result['legs'] and result['valid_until'] <= time.time():
                return jsonify(code='journey_expired', message='This itinerary can no longer be started. Search again.'),409
            with _journey_cache_lock:
                if len(_journey_cache)>=32:_journey_cache.pop(next(iter(_journey_cache)))
                _journey_cache[key]=(time.monotonic(),copy.deepcopy(result))
            return jsonify(result)
        except TimeoutError:
            return jsonify(code='journey_timeout', message='Journey search exceeded its time limit'),504
        except (sqlite3.Error, OSError):
            return jsonify(code='timetable_unavailable', message='The timetable is unavailable'),503
        finally:_journey_slots.release()
    @app.get('/api/journey-locations')
    def journey_locations():
        if 'lat' in request.args or 'lon' in request.args:
            try:
                latitude = float(request.args['lat'])
                longitude = float(request.args['lon'])
            except (KeyError, ValueError):
                raise ValueError('Provide valid latitude and longitude')
            locations = schedule.locations(latitude=latitude, longitude=longitude)
        else:
            query = request.args.get('q', '').strip()
            if not 2 <= len(query) <= 80:
                raise ValueError('Enter 2–80 characters of a stop or intersection name')
            locations = schedule.locations(query)
        return jsonify(locations=locations, source='GTFS stops',
                       distance_type='straight_line', radius_meters=1500,
                       address_search_available=False)
    @app.get('/api/service-alerts')
    def alerts(): return jsonify(alert_snapshot(realtime,schedule))
    @app.get('/api/status')
    def status():
        with schedule.connect() as c:
            coverage=c.execute('SELECT MIN(date),MAX(date) FROM calendar_dates').fetchone()
        return jsonify(schedule_start=coverage[0],schedule_end=coverage[1],schedule_active_today=bool(schedule.services(datetime.now(TZ).date())),timezone=str(TZ),moderation_configured=moderation_configured(),support_email=os.getenv('SUPPORT_EMAIL') or None)
    @app.get('/api/community/config')
    def community_config():
        from backend.services.community_service import CATEGORIES
        return jsonify(categories=[{'id':key,**labels} for key,labels in CATEGORIES.items()],comment_max_length=500)
    @app.get('/api/winter/reports')
    def reports():
        now = int(time.time())
        with db() as c:
            rows=c.execute(f"SELECT r.id,r.stop_id,r.category,r.text,r.created,{EFFECTIVE_REPORT_EXPIRY_SQL} AS expires,COALESCE(SUM(v.value),0) AS votes FROM reports r LEFT JOIN votes v ON r.id=v.report_id WHERE r.state='approved' AND {PUBLIC_REPORT_ACTIVE_SQL} GROUP BY r.id ORDER BY r.created DESC LIMIT 100",{"now":now}).fetchall()
        return jsonify(reports=[{**dict(r),'category_labels':CATEGORIES.get(r['category'],CATEGORIES['other'])} for r in rows],source='Anonymous community reports; unverified')
    @app.post('/api/winter/reports/nearby')
    def nearby_reports():
        ids = nearby_stop_ids(request.get_json())
        now = int(time.time())
        rows = []
        if ids:
            with db() as c:
                rows = c.execute(NEARBY_REPORTS_QUERY, {"stop_ids": json.dumps(ids), "now": now}).fetchall()
        reports = [{**dict(row), 'category_labels': CATEGORIES.get(row['category'], CATEGORIES['other'])} for row in rows]
        return jsonify(reports=reports, count=len(reports), retrieved_at=now)
    @app.post('/api/winter/reports')
    def report():
        from backend.services.community_service import report_fields
        stop,category,text=report_fields(request.get_json(silent=True) or {})
        with schedule.connect() as c:
            row=c.execute('SELECT * FROM stops WHERE stop_id=?',(stop,)).fetchone()
            if not row or dict(row).get('location_type','') not in ('','0',None):raise ValueError('Choose a valid stop')
        now=int(time.time())
        with db() as c:
            # Serialize duplicate lookup and insertion across concurrent requests.
            c.execute('BEGIN IMMEDIATE')
            rows=c.execute(f"SELECT text FROM reports AS r WHERE stop_id=:stop AND category=:category AND {PUBLIC_REPORT_ACTIVE_SQL}", {"stop":stop,"category":category,"now":now}).fetchall()
            import unicodedata
            duplicate=any(' '.join(unicodedata.normalize('NFKC',r['text'] or '').split()).casefold()==text.casefold() for r in rows)
            if duplicate:return jsonify(message='This observation was already submitted. Please do not repeat it.'),409
            cur=c.execute('INSERT INTO reports(stop_id,category,text,created,expires) VALUES(?,?,?,?,?)',(stop,category,text,now,now+REPORT_LIFETIME_SECONDS))
        return jsonify(id=cur.lastrowid,stop_id=stop,category=category,state='pending',created=now,expires=now+REPORT_LIFETIME_SECONDS,message='Queued for moderation; expires in 24 hours'),202
    @app.post('/api/winter/reports/<report_id>/vote')
    def vote(report_id):
        report_id=report_integer(report_id)
        data=request.get_json(silent=True) or {}; value=data.get('value')
        if type(value)!=int or value not in [-1,1]: raise ValueError('Vote must be -1 or 1')
        voter=request.cookies.get('ayo_voter','')
        if len(voter)!=64: voter=secrets.token_hex(32)
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute(f"SELECT 1 FROM reports AS r WHERE id=:id AND state='approved' AND {PUBLIC_REPORT_ACTIVE_SQL}", {"id":report_id,"now":time.time()}).fetchone(): return jsonify(message='Report unavailable'),404
            c.execute('INSERT INTO votes VALUES(?,?,?) ON CONFLICT(report_id,voter) DO UPDATE SET value=excluded.value',(report_id,hashlib.sha256(voter.encode()).hexdigest(),value))
        response=jsonify(status='ok'); response.set_cookie('ayo_voter',voter,max_age=2592000,httponly=True,samesite='Strict',secure=request.is_secure); return response
    @app.post('/api/moderation/reports/<report_id>')
    def moderate(report_id):
        actor=moderator_identity()
        if actor is None: return jsonify(message='Unauthorized'),401
        report_id=report_integer(report_id)
        data=request.get_json(silent=True) or {}
        state=data.get('state')
        reason=data.get('reason','reviewed')
        if not isinstance(reason,str) or reason not in {'reviewed','spam','personal_info','unsafe','incorrect','other','resolved'}:raise ValueError('Invalid moderation reason')
        if state not in ['approved','rejected']: raise ValueError('Invalid state')
        with db() as c:
            n=c.execute('UPDATE reports SET state=? WHERE id=? AND (expires>? OR ?=\'rejected\')',(state,report_id,time.time(),state)).rowcount
            if n:
                c.execute('DELETE FROM report_flags WHERE report_id=?',(report_id,))
                c.execute('INSERT INTO moderation_audit(report_id,state,at,actor,reason) VALUES(?,?,?,?,?)',(report_id,state,int(time.time()),actor,reason))
        return jsonify(updated=n)
    @app.get('/api/moderation/reports')
    def queue():
        if moderator_identity() is None: return jsonify(message='Unauthorized'),401
        with db() as c: rows=c.execute("SELECT * FROM reports WHERE state='pending' AND expires>? ORDER BY created LIMIT 100",(time.time(),)).fetchall()
        return jsonify(reports=[dict(r) for r in rows])
    from backend.services.feature_service import install_features
    install_features(app,lambda:schedule,realtime,db,_journey_slots)
    from backend.services.push_service import install_push
    install_push(app,db,lambda:schedule)
    install_admin(app,db,_privacy_key)
    @app.get('/sw.js')
    def worker(): return app.send_static_file('sw.js'),200,{'Cache-Control':'no-cache','Service-Worker-Allowed':'/'}
