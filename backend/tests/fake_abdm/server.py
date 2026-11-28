"""Run the FAKE gateway as a process for the live check (127.0.0.1 only):

    .venv/bin/python -m tests.fake_abdm.server --port 8350 --our-base-url http://127.0.0.1:8300/abdm

It posts its callbacks to ``--our-base-url`` and never contacts anything else.
"""

from __future__ import annotations

import argparse

import uvicorn

from tests.fake_abdm.app import make_fake
from tests.fake_abdm.state import FakeState


def main() -> None:
    parser = argparse.ArgumentParser(description="FAKE ABDM gateway (tests only)")
    parser.add_argument("--port", type=int, default=8350)
    parser.add_argument("--our-base-url", required=True)
    args = parser.parse_args()
    if not args.our_base_url.startswith(("http://127.0.0.1", "http://localhost")):
        raise SystemExit("the fake gateway only calls back to 127.0.0.1 / localhost")
    state = FakeState()
    app = make_fake(state, our_base_url=args.our_base_url)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
