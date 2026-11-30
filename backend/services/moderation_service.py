"""Operator review and anonymous abuse workflow. No moderator secret reaches a page."""
import hashlib
import hmac
import json
import os
import re
import time
from flask import current_app, jsonify, request
from backend.services.community_service import PUBLIC_REPORT_ACTIVE_SQL, report_integer

REASONS={'spam','personal_info','unsafe','incorrect','other'}
PLACEHOLDERS = {
    'change-me', 'changeme', 'generate-a-random-32-byte-secret',
    'placeholder', 'replace-me', 'your-token-here',
}

def _distinct_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate moderator identity')
        result[key] = value
    return result


def load_moderator_credentials(*, production):
    named = os.getenv('MODERATOR_TOKENS')
    shared = os.getenv('MODERATOR_TOKEN')
    shared_name = os.getenv('MODERATOR_NAME')
    if named is not None:
        if shared is not None or shared_name is not None:
            raise RuntimeError('MODERATOR_TOKENS cannot be combined with MODERATOR_TOKEN or MODERATOR_NAME')
        try:
            tokens = json.loads(named, object_pairs_hook=_distinct_json_keys)
        except (ValueError, RecursionError):
            raise RuntimeError('MODERATOR_TOKENS must be a valid JSON object with unique identities') from None
        if not isinstance(tokens, dict) or not tokens:
            raise RuntimeError('MODERATOR_TOKENS must contain at least one named credential')
    elif shared is not None:
        tokens = {'operator' if shared_name is None else shared_name: shared}
    elif production or shared_name is not None:
        raise RuntimeError('Configure MODERATOR_TOKENS or MODERATOR_TOKEN')
    else:
        return {}

    minimum = 32 if production or named is not None else 1
    for name, token in tokens.items():
        if name == 'system' or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', name):
            raise RuntimeError('Invalid moderator identity')
        if not isinstance(token, str) or len(token) < minimum or not re.fullmatch(r'[!-~]+', token):
            raise RuntimeError('Invalid moderator credential')
        normalized = token.lower().replace('_', '-')
        if 'replace-with' in normalized or normalized in PLACEHOLDERS:
            raise RuntimeError('Invalid moderator credential')
    if len(set(tokens.values())) != len(tokens):
        raise RuntimeError('Moderator credentials must be distinct')
    return tokens


def _request_credentials():
    try:
        return load_moderator_credentials(production=current_app.config.get('AYO_PRODUCTION', False))
    except RuntimeError:
        return {}


def moderation_configured():
    return bool(_request_credentials())


def moderator_identity():
    supplied = request.headers.get('Authorization', '').encode()
    actor = None
    for name, token in _request_credentials().items():
        if hmac.compare_digest(supplied, ('Bearer ' + token).encode()):
            actor = name
    return actor

def install_admin(app,db,privacy_key):
    @app.get('/api/moderation/queue')
    def review_queue():
        actor=moderator_identity()
        if not actor:return jsonify(message='Unauthorized'),401
        state=request.args.get('state','pending')
        if state not in {'pending','held','approved','rejected','flagged'}:raise ValueError('Invalid review state')
        cursors = request.args.getlist('after')
        if len(cursors) > 1: raise ValueError('Invalid cursor')
        after = report_integer(cursors[0] if cursors else '0', cursor=True)
        with db() as c:
            predicate="EXISTS(SELECT 1 FROM report_flags f WHERE f.report_id=r.id)" if state=='flagged' else 'r.state=?'
            params=[after]+([] if state=='flagged' else [state])
            rows=c.execute('SELECT r.*, (SELECT COUNT(*) FROM report_flags f WHERE f.report_id=r.id) AS flags FROM reports r WHERE r.id>? AND '+predicate+' ORDER BY r.id LIMIT 50',params).fetchall()
        return jsonify(reports=[dict(r) for r in rows],next_cursor=rows[-1]['id'] if len(rows)==50 else None,reviewer=actor)
    @app.get('/api/moderation/summary')
    def summary():
        if not moderator_identity():return jsonify(message='Unauthorized'),401
        now=int(time.time())
        with db() as c:
            counts={r[0]:r[1] for r in c.execute('SELECT state,COUNT(*) FROM reports WHERE expires>? GROUP BY state',(now,))}
            oldest=c.execute("SELECT MIN(created) FROM reports WHERE state IN ('pending','held') AND expires>?",(now,)).fetchone()[0]
            flags=c.execute('SELECT COUNT(*) FROM report_flags').fetchone()[0]
            worker={r[0]:r[1] for r in c.execute('SELECT name,heartbeat FROM worker_status')}
        return jsonify(active_by_state=counts,oldest_wait_seconds=max(0,now-oldest) if oldest else 0,flags=flags,worker=worker)
    @app.get('/api/moderation/audit')
    def audit():
        if not moderator_identity():return jsonify(message='Unauthorized'),401
        with db() as c: rows=c.execute('SELECT report_id,state,at,actor,reason FROM moderation_audit ORDER BY at DESC,rowid DESC LIMIT 100').fetchall()
        return jsonify(actions=[dict(r) for r in rows])
    @app.post('/api/winter/reports/<report_id>/flag')
    def flag(report_id):
        report_id=report_integer(report_id)
        reason=(request.get_json(silent=True) or {}).get('reason')
        if not isinstance(reason,str) or reason not in REASONS:raise ValueError('Choose a valid abuse reason')
        # Per-peer deduplication prevents clearing cookies from multiplying flags.
        identity=hmac.new(privacy_key,(str(int(time.time()//86400))+':'+(request.remote_addr or '')).encode(),hashlib.sha256).hexdigest()
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute(f"SELECT 1 FROM reports AS r WHERE id=:id AND state='approved' AND {PUBLIC_REPORT_ACTIVE_SQL}", {"id":report_id,"now":time.time()}).fetchone():return jsonify(message='Report unavailable'),404
            c.execute('INSERT INTO report_flags VALUES(?,?,?,?) ON CONFLICT(report_id,identity) DO UPDATE SET reason=excluded.reason',(report_id,identity,reason,int(time.time())))
            count=c.execute('SELECT COUNT(*) FROM report_flags WHERE report_id=?',(report_id,)).fetchone()[0]
            if count>=3:
                c.execute("UPDATE reports SET state='held' WHERE id=?",(report_id,))
                c.execute("INSERT INTO moderation_audit(report_id,state,at,actor,reason) VALUES(?,'held',?,'system','abuse_threshold')",(report_id,int(time.time())))
        return jsonify(status='queued_for_review')
