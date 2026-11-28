"""Plan 07: money. Labs, and only labs, are billed by the network (design §9).

★ NOTHING on the order, result, critical-alert, list or messaging paths imports this package (P7-8, a static test):
  a billing fault can never fail a completion, an alert or a status change. Billing READS order history and writes
  only its own tables.
★ Integer paise everywhere (P7-15): no float, no Decimal, no true division, no round() (an AST test).
"""
