import csv, json, subprocess, sys, time, datetime
import urllib.request, urllib.error
from pathlib import Path

BASE = Path(__file__).resolve().parent
RECEIPTS = BASE / "receipts.jsonl"
DEDUP = BASE / "processed_events.txt"
LOG = BASE / "testing_logs.txt"
MATRIX = BASE / "Test_Case_Matrix.csv"


def count():
    if not RECEIPTS.exists():
        return 0
    text = RECEIPTS.read_text(encoding="utf-8")
    return sum(1 for l in text.splitlines() if l.strip())


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg):
    print(msg)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(msg + "\n")


def post(raw, sig):
    req = urllib.request.Request(
        "http://127.0.0.1:8765/webhook", data=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": sig})
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return res.status, res.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode()


def main():
    if RECEIPTS.exists() or DEDUP.exists():
        raise SystemExit("State fresh nahi hai. Servers band karo, "
                         "receipts.jsonl aur processed_events.txt delete karo, "
                         "phir dobara chalao.")
    if LOG.exists():
        LOG.unlink()

    with open(MATRIX, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        rows = list(reader)

    log("=== LOCAL FIXTURE TESTS (no live Stripe, no real payments) ===")
    log("Started: " + now())
    log("")

    for row in rows:
        case = row["Case"]
        before = count()
        ts = now()
        p = subprocess.run([sys.executable, "sign_and_send.py", case],
                           capture_output=True, text=True, cwd=BASE)
        after = count()
        out = p.stdout.strip()
        try:
            data = json.loads(out.splitlines()[-1])
            actual = data["http_status"]
        except Exception:
            actual = "ERROR"
        delta = after - before
        ok = (str(actual) == row["Expected HTTP"].strip()
              and delta == int(row["Expected new receipts"]))
        row["Actual HTTP"] = actual
        row["Actual receipt delta"] = delta
        row["Timestamp"] = ts
        row["Result"] = "PASS" if ok else "FAIL"
        row["Evidence"] = "testing_logs.txt + receipts.jsonl line count"
        log("[%s] CASE=%s" % (ts, case))
        log("  command: " + row["Command"])
        err = p.stderr.strip()
        log("  response: " + out + ((" | stderr: " + err[-300:]) if err else ""))
        log("  receipts before=%d after=%d delta=%d | expected HTTP=%s expected delta=%s | %s"
            % (before, after, delta, row["Expected HTTP"],
               row["Expected new receipts"], row["Result"]))
        log("")
        time.sleep(0.5)

    with open(MATRIX, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    # ---- Retry regression (flag hata ke dobara bhejna) ----
    log("=== RETRY REGRESSION (receiver flags removed, same event IDs) ===")
    import sign_and_send as s
    for case in ("receiver_failure", "timeout"):
        raw, sig = s.build(case)
        before = count()
        ts = now()
        code, body = post(raw, sig)
        after = count()
        log("[%s] RETRY CASE=%s" % (ts, case))
        log("  response: " + json.dumps({"http_status": code, "body": body}))
        log("  receipts before=%d after=%d delta=%d (expected HTTP 200, delta 1)"
            % (before, after, after - before))
        log("")
    log("Finished: " + now())


if __name__ == "__main__":
    main()