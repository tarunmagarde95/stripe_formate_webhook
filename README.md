# Stripe-format Checkout Webhook Listener (Local)

Python 3.9+ webhook listener (standard library only) that verifies
Stripe-format `checkout.session.completed` events and forwards four approved
fields to a local notification receiver. Tested with local fixtures only; no
live Stripe credentials, real payments or Stripe CLI were used.

## Files
- `listener.py` - webhook listener (my implementation)
- `receiver.py` - local notification receiver (supplied)
- `sign_and_send.py` - signed-event sender (supplied)
- `run_all_tests.py` - runs the 12 scenarios and fills the matrix/logs
- `events/`, `checkout_transactions.csv` - fixtures and reference data
- `Test_Case_Matrix.csv`, `testing_logs.txt` - test evidence

## Environment variables (never commit real values)
| Name | Purpose |
|---|---|
| WEBHOOK_SECRET | HMAC-SHA256 signing secret |
| RECEIVER_TOKEN | Bearer token for the receiver |
| RECEIVER_URL | e.g. http://127.0.0.1:8766/notify |
| DEDUP_FILE | optional, path of processed-event-ID file |

PowerShell:
    $env:WEBHOOK_SECRET = '<your value>'
    $env:RECEIVER_TOKEN = '<your value>'
    $env:RECEIVER_URL   = 'http://127.0.0.1:8766/notify'
Use the same values in all three terminals.

## Run
1. Terminal 1: `python receiver.py`  (127.0.0.1:8766, POST /notify)
2. Terminal 2: `python listener.py`  (127.0.0.1:8765, POST /webhook)
3. Terminal 3: `python run_all_tests.py` (needs fresh state: delete
   `receipts.jsonl` and `processed_events.txt` after stopping servers)
   or a single case: `python sign_and_send.py valid`

## Endpoints
- `POST /webhook` (listener): header `Stripe-Signature: t=<unix>,v1=<hex>`
- `POST /notify` (receiver): `Authorization: Bearer <RECEIVER_TOKEN>`

## Responses
| Code | Meaning |
|---|---|
| 200 | forwarded, duplicate (not forwarded) or ignored event type |
| 400 | malformed JSON, missing or wrong-type field |
| 401 | missing/invalid signature or timestamp outside 300 s |
| 422 | payment not paid or mismatch with reference CSV |
| 502 | receiver error/unreachable |
| 504 | receiver timeout (2 s) |

## Security notes
No secrets in code; signature and tokens are never logged; listener binds
to loopback only.