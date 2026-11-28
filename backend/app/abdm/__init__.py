"""Plan 06: the ABDM connector (design §8, §10 ``connectors/abdm``).

★ ISOLATION (P6-1): only ``app/results/abha.py`` (lazily), ``app/outbox/handlers.py``, ``app/outbox/worker.py``,
  ``app/main.py``, ``app/cli.py`` and ``app/models_registry.py`` import this package. It never imports ``app.billing``.
★ THE SWITCH (P6-2): with ``ABDM_ENABLED`` false the core behaves exactly as before.
★ HONEST WORDING: everything here is tested against our FAKE gateway (``tests/fake_abdm``) only — NOT on the ABDM
  sandbox. Paths and body shapes come from the research note (docs/research/06-abdm-hiecm-v3.md), written once in
  ``operations.py`` and the fake's fixtures, so that Part B corrects them in one place.
"""
