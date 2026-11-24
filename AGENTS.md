# Project scope

This is the neutral health order network (`abha_connection`). It is a separate product from the
EHR in `../online-clinic` and from the owner's hospital (MSHS) work.

- Read `CLAUDE.md` first, then `docs/research/README.md`.
- Do not write to or depend on the EHR folder. Reading is allowed only to copy the parts the approved
  design lists (`abha-identity-service`, `pharmacy-network-service`). The EHR is only a client of this
  network's public API.
- The `mshs-clinical-data-safety` skill does not apply here.
- Use realistic fictional people and organisations in tests and examples. Never real patient data.
- The design `docs/superpowers/specs/2026-11-23-lab-order-network-design.md` is approved. Build only what
  an approved plan in `docs/superpowers/plans/` describes; plan 01 (foundation) is built.
