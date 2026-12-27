"""A real local HTTP receiver that initially fails once, then validates and accepts."""
import json
import hashlib
import hmac
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

@contextmanager
def receiver(secret):
    received={}
    attempts={}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_): pass
        def do_POST(self):
            raw=self.rfile.read(int(self.headers['Content-Length']))
            item=json.loads(raw)
            key=self.headers.get('Idempotency-Key')
            expected="sha256="+hmac.new(secret.encode(),raw,hashlib.sha256).hexdigest()
            if not key or key!=item["event_key"] or not hmac.compare_digest(expected,self.headers.get("X-Qinghe-Signature","")):
                self.send_response(400);self.end_headers();return
            attempts[key]=attempts.get(key,0)+1
            if item["kind"]=="issued_product" and attempts[key]==1:
                self.send_response(503);self.end_headers();return
            if key in received and received[key]!=item:
                self.send_response(409);self.end_headers();return
            received[key]=item
            self.send_response(204);self.end_headers()
    http=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
    try:
        yield f'http://127.0.0.1:{http.server_port}/notify',received,attempts
    finally:
        http.shutdown();http.server_close();thread.join()

def verify(base,received,attempts,run_id):
    import http_smoke
    http_smoke.BASE=base
    reviewer=http_smoke.login("reviewer")
    expected_key=f"issued:{run_id}"
    started=time.monotonic()
    for _ in range(45):
        rows=http_smoke.call('/api/notifications',reviewer)
        pending=[r for r in rows if r['status']!='delivered']
        if expected_key in received and any(x['kind']=='quality_alert' for x in received.values()) and not pending:break
        time.sleep(1)
    else:raise AssertionError('external delivery did not complete')
    product=received[expected_key]['data']
    assert product['status']=='issued' and len(product['points'])==40
    assert product==http_smoke.call(f'/api/forecasts/{run_id}/product',reviewer)
    assert attempts[expected_key]>=2
    assert all(r['status']=='delivered' for r in rows)
    assert all(x['data']['status']=='issued' for x in received.values() if x['kind'] in ('issued_product','flood_warning'))
    assert set(x['kind'] for x in received.values()) >= {'issued_product','flood_warning','quality_alert'}
    assert len([x for x in received.values() if x['kind']=='issued_product'])==1
    return {'status':'PASS','transport':'real HTTP loopback','hmac_validated':True,'transient_503_retried':True,
            'issued_attempts':attempts[expected_key],'signed_product_matches_export':True,
            'no_unsigned_product':True,'distinct_messages':len(received),'kinds':sorted(set(x['kind'] for x in received.values())),
            'wait_seconds_after_qc':round(time.monotonic()-started,3)}
