"""Run the FAKE gateway as a process for the live check (127.0.0.1 only):

    .venv/bin/python -m tests.fake_abdm.server --port 8350 --our-base-url http://127.0.0.1:8300/abdm

It posts its callbacks to ``--our-base-url`` and never contacts anything else.
"""

from __future__ import annotations

import argparse

import uvicorn

from tests.fake_abdm.app import make_fake
from tests.fake_abdm.state import FakeState


def _persist_key(state: FakeState, path: str, attr: str = "callback_key") -> None:
    import os

    from cryptography.hazmat.primitives import serialization
    if os.path.exists(path):
        with open(path, "rb") as fh:
            setattr(state, attr, serialization.load_pem_private_key(fh.read(), password=None))
        return
    pem = getattr(state, attr).private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)


def main() -> None:
    parser = argparse.ArgumentParser(description="FAKE ABDM gateway (tests only)")
    parser.add_argument("--port", type=int, default=8350)
    parser.add_argument("--our-base-url", required=True)
    parser.add_argument("--key-file", help="keep the TEST callback-signing key here (0600) so a restarted fake signs "
                                           "with the key the API was configured with")
    args = parser.parse_args()
    if not args.our_base_url.startswith(("http://127.0.0.1", "http://localhost")):
        raise SystemExit("the fake gateway only calls back to 127.0.0.1 / localhost")
    state = FakeState(hiu_push_url=f"http://127.0.0.1:{args.port}/_hiu/push")     # review round 1 (P-8)
    if args.key_file:
        _persist_key(state, args.key_file)
        _persist_key(state, args.key_file + ".consent", "consent_key")      # review round 2 (Q-14)
    app = make_fake(state, our_base_url=args.our_base_url)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
