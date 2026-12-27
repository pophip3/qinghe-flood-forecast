"""Persisted automatic quality checks and duty-group inbox and transactional notifications."""
import os
import time
import hashlib
from datetime import datetime,timezone,timedelta
from pathlib import Path
from .store import log,utc_now,connect
from .qc import validate_csv

def interval():
    return max(5,min(240,int(os.getenv("QINGHE_QC_INTERVAL_SECONDS","60"))))

def initialize(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS quality_schedule(id INTEGER PRIMARY KEY CHECK(id=1), next_run TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS quality_inspections(id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, scanned INTEGER NOT NULL DEFAULT 0, alerts INTEGER NOT NULL DEFAULT 0, duration_ms INTEGER, status TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS quality_alerts(id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL, target TEXT NOT NULL, code TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL, recipient TEXT NOT NULL DEFAULT 'duty-group', acknowledged_at TEXT, acknowledged_by TEXT);
    """)
    conn.execute("INSERT OR IGNORE INTO quality_schedule VALUES(1,?)",(utc_now(),))

def inspect(conn,force=False,operator="system-qc"):
    now=utc_now()
    if not force and conn.execute("SELECT next_run FROM quality_schedule WHERE id=1").fetchone()[0]>now: return None
    t=time.monotonic()
    rid=conn.execute("INSERT INTO quality_inspections(started_at,status) VALUES(?,'running')",(now,)).lastrowid
    count=0; new=0
    def alert(target,code,message,identity):
        nonlocal new
        fingerprint=hashlib.sha256(f"{target}|{code}|{message}|{identity}".encode()).hexdigest()
        cur=conn.execute("INSERT OR IGNORE INTO quality_alerts(fingerprint,target,code,message,created_at) VALUES(?,?,?,?,?)",(fingerprint,target,code,message,utc_now()))
        new+=cur.rowcount
        if cur.rowcount:
            from .notifications import enqueue
            enqueue(conn,f"qc:{fingerprint}","quality_alert",{"alert_id":cur.lastrowid,"target":target,
                "code":code,"message":message,"created_at":utc_now()})
    for row in conn.execute("SELECT i.id,i.sha256,q.code,q.message,q.row_no FROM ingestions i JOIN qc_issues q ON i.id=q.ingestion_id WHERE i.status='rejected'"):
        alert(f"ingestion:{row['id']}",row["code"],row["message"],f"{row['sha256']}:{row['row_no']}")
    for row in conn.execute("SELECT d.id,d.csv_text,d.event_name FROM datasets d JOIN (SELECT event_name,MAX(version) v FROM datasets GROUP BY event_name) x ON d.event_name=x.event_name AND d.version=x.v"):
        count+=1
        data=row["csv_text"].encode()
        _,issues,_=validate_csv(data)
        for i in issues: alert(f"dataset:{row['id']}",i["code"],i["message"],f"{hashlib.sha256(data).hexdigest()}:{i['row_no']}")
    inbox=os.getenv("QINGHE_INBOX_DIR")
    if inbox:
        root=Path(inbox)
        if not root.is_dir(): alert("inbox","missing_directory","配置的待巡检目录不可用",inbox)
        else:
            for f in sorted(root.glob("*.csv")):
                if not f.is_file(): continue
                count+=1
                try:
                    with f.open("rb") as stream: data=stream.read(2_000_001)
                    _,issues,_=validate_csv(data)
                    for i in issues: alert(f"inbox:{f.name}",i["code"],i["message"],f"{hashlib.sha256(data).hexdigest()}:{i['row_no']}")
                except OSError as exc: alert(f"inbox:{f.name}","read_error",str(exc),f.name)
    elapsed=round((time.monotonic()-t)*1000)
    conn.execute("UPDATE quality_inspections SET finished_at=?,scanned=?,alerts=?,duration_ms=?,status='completed' WHERE id=?",(utc_now(),count,new,elapsed,rid))
    conn.execute("UPDATE quality_schedule SET next_run=? WHERE id=1",((datetime.now(timezone.utc)+timedelta(seconds=interval())).isoformat(timespec="seconds"),))
    log(conn,operator,"quality_inspect","quality_inspection",rid,{"scanned":count,"new_alerts":new,"duration_ms":elapsed})
    return dict(conn.execute("SELECT * FROM quality_inspections WHERE id=?",(rid,)).fetchone())

def poll(path):
    with connect(path,write=True) as conn:
        return inspect(conn)

def arrival_report(conn,date):
    """Observed files arriving on UTC date, not live station telemetry.

    Denominator: rows in each uniquely identified, parsable imported CSV; only
    a finite nonnegative station value counts as received. Malformed files
    without parseable rows are reported separately, never treated as 100%.
    """
    import io
    import pandas as pd
    import numpy as np
    from .qc import STATIONS,RAIN_COLS
    totals={s:{"station":s,"expected":0,"valid":0} for s in STATIONS}
    seen=set(); skipped=0
    rows=list(conn.execute("SELECT sha256,raw_content,status FROM ingestions WHERE substr(uploaded_at,1,10)=?",(date,)))
    for row in rows:
        if row["sha256"] in seen: continue
        seen.add(row["sha256"])
        try:
            if row["raw_content"] is None: raise ValueError("raw unavailable")
            df=pd.read_csv(io.BytesIO(row["raw_content"]),encoding="utf-8-sig")
            if df.empty or len(df)>5000: raise ValueError("missing rows")
        except (ValueError,UnicodeError,pd.errors.ParserError):
            skipped+=1;continue
        for station,col in zip(STATIONS,RAIN_COLS):
            v=totals[station];v["expected"]+=len(df)
            if col in df:
                a=pd.to_numeric(df[col],errors="coerce").to_numpy(float)
                v["valid"]+=int((np.isfinite(a)&(a>=0)).sum())
    for v in totals.values():
        v["missing_or_invalid"]=v["expected"]-v["valid"]
        v["arrival_rate"]=v["valid"]/v["expected"] if v["expected"] else None
    return {"scope":"uploaded_csv_received_rows_utc","import_attempts":len(rows),"unique_files":len(seen),
            "unparseable_files":skipped,"rejected_imports":sum(r["status"]=="rejected" for r in rows),
            "stations":list(totals.values())}
