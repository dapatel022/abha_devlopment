"""A local FAKE of ABDM's gateway, ABHA service and a health-information user (HIU), for tests and the live check.

★ It is written from the research note (docs/research/06-abdm-hiecm-v3.md), NOT from the sandbox: every fixture body is
  UNCONFIRMED until Part B replaces it with a real (scrubbed) exchange. "Works against our fake" never means "works with
  ABDM".
★ It never contacts anything but our own app (in-process in the suite; over 127.0.0.1 in the live check).
"""
