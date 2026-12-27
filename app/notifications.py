"""Durable signed-product and QC notifications. External delivery is opt-in."""
import json
import os
import hashlib
import hmac
from datetime import datetime, timezone, timedelta
import httpx
from .store import connect, log, utc_now

def initialize(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS notification_outbox(
       id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE,
       kind TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
       status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
       next_attempt TEXT NOT NULL, delivered_at TEXT, last_error TEXT);
    CREATE INDEX IF NOT EXISTS idx_notification_due ON notification_outbox(status,next_attempt);
    """)

def enqueue(conn, key, kind, payload):
    now=utc_now()
    conn.execute("""INSERT OR IGNORE INTO notification_outbox(event_key,kind,payload_json,created_at,next_attempt)
                    VALUES(?,?,?,?,?)""",
                 (key,kind,json.dumps({"event_key":key,"kind":kind,"recipient":"duty-group",
                    "data":payload},ensure_ascii=False,sort_keys=True,allow_nan=False),now,now))

def public_rows(conn, limit=100):
    return [dict(r) for r in conn.execute("""SELECT id,event_key,kind,created_at,status,attempts,next_attempt,
               delivered_at,last_error FROM notification_outbox ORDER BY id DESC LIMIT ?""",(limit,))]

def poll(path):
    """One worker per forecast process. Receivers must deduplicate Idempotency-Key."""
    url=os.getenv("QINGHE_NOTIFICATION_URL","").strip()
    if not url:
        return 0
    secret=os.getenv("QINGHE_NOTIFICATION_SECRET","")
    with connect(path) as conn:
        due=[dict(r) for r in conn.execute("""SELECT * FROM notification_outbox
                 WHERE status='pending' AND next_attempt<=? ORDER BY id LIMIT 20""",(utc_now(),))]
    for item in due:
        body=item["payload_json"].encode("utf-8")
        headers={"Content-Type":"application/json","Idempotency-Key":item["event_key"]}
        if secret:
            headers["X-Qinghe-Signature"]="sha256="+hmac.new(secret.encode(),body,hashlib.sha256).hexdigest()
        error=None
        try:
            with httpx.Client(timeout=5,trust_env=False,follow_redirects=False) as client:
                response=client.post(url,content=body,headers=headers)
                response.raise_for_status()
        except (httpx.HTTPError,ValueError) as exc:
            error=type(exc).__name__  # do not store URL, credential or response body
        attempt=item["attempts"]+1
        now=utc_now()
        next_at=(datetime.now(timezone.utc)+timedelta(seconds=min(120,5*2**min(attempt-1,5)))).isoformat(timespec="seconds")
        with connect(path,write=True) as conn:
            cur=conn.execute("""UPDATE notification_outbox SET attempts=?,status=?,next_attempt=?,
                     delivered_at=?,last_error=? WHERE id=? AND status='pending' AND attempts=?""",
                     (attempt,"pending" if error else "delivered",next_at,None if error else now,error,item["id"],item["attempts"]))
            if cur.rowcount:
                log(conn,"system-notify","notification_retry" if error else "notification_delivered",
                    "notification",item["id"],{"event_key":item["event_key"],"attempt":attempt,"error":error})
    return len(due)
