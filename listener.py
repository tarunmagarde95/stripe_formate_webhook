import os, csv, json, hmac, hashlib, time, threading, socket
import urllib.request, urllib.error
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = Path(__file__).resolve().parent

# ---------- Config (secrets sirf environment variables se) ----------
TOLERANCE_SECONDS = 300
FORWARD_TIMEOUT = 2
REFERENCE_CSV = BASE / "checkout_transactions.csv"
DEDUP_FILE = Path(os.environ.get("DEDUP_FILE", BASE / "processed_events.txt"))

# CSV ke column names. Agar tumhari CSV me alag naam ho to yahan badlo.
COL_SESSION = "session_id"
COL_EMAIL = "customer_email"
COL_AMOUNT = "amount_total"
COL_CURRENCY = "currency"

_lock = threading.Lock()  # concurrent requests se duplicate forward na ho


# ---------- Duplicate protection (restart ke baad bhi yaad rahe) ----------
def load_processed():
    if DEDUP_FILE.exists():
        return set(l.strip() for l in DEDUP_FILE.read_text().splitlines() if l.strip())
    return set()

PROCESSED = load_processed()

def mark_processed(event_id):
    with open(DEDUP_FILE, "a") as f:
        f.write(event_id + "\n")
        f.flush()
        os.fsync(f.fileno())
    PROCESSED.add(event_id)


# ---------- Reference CSV ----------
def load_reference():
    rows = {}
    with open(REFERENCE_CSV, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows[(r.get(COL_SESSION) or "").strip()] = r
    return rows


# ---------- Signature verification ----------
def verify_signature(raw, header):
    """Stripe-Signature: t=<unix>,v1=<hex>. Signed payload = t + '.' + raw body."""
    secret = os.environ["WEBHOOK_SECRET"].encode()
    if not header:
        return False
    ts, sigs = None, []
    for part in header.split(","):
        k, _, v = part.strip().partition("=")
        if k == "t":
            ts = v
        elif k == "v1":
            sigs.append(v)
    if ts is None or not sigs:
        return False
    try:
        ts_int = int(ts)
    except ValueError:
        return False
    if abs(time.time() - ts_int) > TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret, ts.encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in sigs)


# ---------- Validation ----------
def is_nonempty_str(v):
    return isinstance(v, str) and v.strip() != ""

def extract_fields(event):
    """Return (fields, error). Missing/wrong-type => error (400)."""
    if not isinstance(event, dict):
        return None, "payload must be a JSON object"
    if not is_nonempty_str(event.get("id")):
        return None, "missing or invalid event id"
    if not is_nonempty_str(event.get("type")):
        return None, "missing or invalid event type"
    if event["type"] != "checkout.session.completed":
        return {"ignored": True}, None
    data = event.get("data")
    obj = data.get("object") if isinstance(data, dict) else None
    if not isinstance(obj, dict):
        return None, "missing data.object"
    amount = obj.get("amount_total")
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        return None, "amount_total must be a positive integer"
    for key in ("id", "customer_email", "currency", "payment_status"):
        if not is_nonempty_str(obj.get(key)):
            return None, "missing or invalid field: " + key
    return {
        "event_id": event["id"],
        "session_id": obj["id"],
        "customer_email": obj["customer_email"],
        "amount_total": amount,
        "currency": obj["currency"],
        "payment_status": obj["payment_status"],
    }, None


# ---------- Forwarding ----------
def forward(payload):
    """Return (status_code, error_message). 200 => success."""
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        os.environ["RECEIVER_URL"], data=body, method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ["RECEIVER_TOKEN"],
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=FORWARD_TIMEOUT) as resp:
            if resp.status == 200:
                return 200, None
            return 502, "receiver returned status %d" % resp.status
    except urllib.error.HTTPError as e:
        return 502, "receiver returned status %d" % e.code
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            return 504, "receiver timeout"
        return 502, "receiver unreachable"
    except (socket.timeout, TimeoutError):
        return 504, "receiver timeout"
    except Exception:
        return 502, "receiver error"


# ---------- Main logic ----------
def process_event(raw, signature):
    try:
        # 1. Signature pehle, JSON parse se pehle
        if not verify_signature(raw, signature):
            return 401, {"error": "invalid or missing signature"}

        # 2. JSON parse
        try:
            event = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return 400, {"error": "malformed JSON"}

        fields, err = extract_fields(event)
        if err:
            return 400, {"error": err}
        if fields.get("ignored"):
            return 200, {"status": "ignored", "reason": "event type not handled"}

        # 3. Payment validation
        if fields["payment_status"] != "paid":
            return 422, {"error": "payment not completed"}

        # 4. Reference CSV se exact match
        ref = load_reference().get(fields["session_id"])
        if ref is None:
            return 422, {"error": "session not found in reference"}
        if ((ref.get(COL_EMAIL) or "").strip() != fields["customer_email"]
                or (ref.get(COL_AMOUNT) or "").strip() != str(fields["amount_total"])
                or (ref.get(COL_CURRENCY) or "").strip() != fields["currency"]):
            return 422, {"error": "transaction does not match reference"}

        # 5. Duplicate check + forward (lock ke andar, taaki concurrent safe ho)
        with _lock:
            if fields["event_id"] in PROCESSED:
                return 200, {"status": "duplicate", "forwarded": False}
            payload = {k: fields[k] for k in
                       ("session_id", "customer_email", "amount_total", "currency")}
            code, msg = forward(payload)
            if code != 200:
                return code, {"error": msg}   # failure ko completed mark nahi karna
            mark_processed(fields["event_id"])
        return 200, {"status": "forwarded"}
    except Exception:
        return 500, {"error": "internal error"}   # koi secret/traceback nahi


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != '/webhook': code, result = 404, {'error': 'route'}
        else:
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 65536: raise ValueError()
                code, result = process_event(self.rfile.read(size), self.headers.get('Stripe-Signature', ''))
            except ValueError: code, result = 400, {'error': 'body length'}
            except NotImplementedError: code, result = 501, {'error': 'integration unfinished'}
        data = json.dumps(result).encode(); self.send_response(code); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass  # default log me headers/secrets na aayein

if __name__ == '__main__':
    if not all(os.environ.get(k) for k in ('WEBHOOK_SECRET', 'RECEIVER_TOKEN', 'RECEIVER_URL')): raise SystemExit('Configure environment first')
    ThreadingHTTPServer(('127.0.0.1', 8765), Handler).serve_forever()