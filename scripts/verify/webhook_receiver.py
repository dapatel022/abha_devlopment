"""A tiny local webhook receiver for scripts/verify/orders-check.sh (127.0.0.1 only; allowed as a target in local/test).

    python3 webhook_receiver.py PORT OUT_FILE      # one JSON line per request: {"path", "headers", "body"}
        → answers 200; while a file OUT_FILE.refuse exists it answers 400 instead (plan 07's replay check)
    WEBHOOK_SECRET=… python3 webhook_receiver.py --verify OUT_FILE PATH
        → checks every request to PATH: HMAC-SHA256(secret, "<t>." + body) matches, t within 300 s of its receipt;
          prints "<count> verified" and one line per event: "<order_id> <seq> <status>"; exits 1 on any mismatch.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def serve(port: int, out: str) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            with open(out, "a") as f:
                f.write(json.dumps({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                    "body": body.decode(), "received": time.time()}) + "\n")
            import os
            self.send_response(400 if os.path.exists(out + ".refuse") else 200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):  # no access log
            pass

    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


def verify(out: str, path: str, secret: str) -> int:  # the secret comes from the environment, never argv
    count, bad, lines = 0, 0, []
    for raw in open(out):
        request = json.loads(raw)
        if request["path"] != path:
            continue
        count += 1
        parts = dict(p.split("=", 1) for p in request["headers"]["x-network-signature"].split(","))
        expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + request["body"].encode(),
                            hashlib.sha256).hexdigest()
        # fresh AT RECEIPT, as a real receiver checks it (plan 06 round 1: a long run made early deliveries "old" when
        # the script verified them minutes later)
        fresh = abs(request.get("received", time.time()) - int(parts["t"])) < 300
        if not (hmac.compare_digest(expected, parts["v1"]) and fresh):
            bad += 1
        event = json.loads(request["body"])
        if request["headers"]["x-network-event-id"] != event["id"]:
            bad += 1
        lines.append(f"{event['order_id']} {event['seq']} {event['status']}")
    print(f"{count - bad} verified, {bad} bad")
    for line in sorted(set(lines)):
        print(line)
    return 1 if bad or not count else 0


if __name__ == "__main__":
    if sys.argv[1] == "--verify":
        import os
        sys.exit(verify(sys.argv[2], sys.argv[3], os.environ["WEBHOOK_SECRET"]))
    serve(int(sys.argv[1]), sys.argv[2])
