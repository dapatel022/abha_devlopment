"""A fake HIU (tests and the live check only): it hands out its own Fidelius key material per transaction, receives
pushed pages at ``/_hiu/push`` on the fake gateway, decrypts every entry with its own key, checks the MD5 checksum and
records the decoded bundles. Test data only."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from app.abdm import fidelius


@dataclass
class FakeHiu:
    push_url: str = "http://127.0.0.1:8350/_hiu/push"
    keys: dict = field(default_factory=dict)              # transaction id → our KeyMaterial
    pages: dict = field(default_factory=dict)             # transaction id → [(pageNumber, pageCount)]
    bundles: dict = field(default_factory=dict)           # transaction id → [(careContextReference, bundle dict)]
    hip_keys: dict = field(default_factory=dict)          # transaction id → {(public key, nonce)} the HIP used
    #: transaction id → [(ciphertext b64, public key, nonce)] as pushed (review r1 P-11: key/IV reuse probes).
    ciphertexts: dict = field(default_factory=dict)
    checksum_failures: int = 0
    answer_status: int = 202

    def new_key_material(self, transaction_id: str) -> dict:
        km = fidelius.generate_key_material()
        self.keys[transaction_id] = km
        return {"public_key": km.public_key_b64, "nonce": km.nonce_b64}

    def receive(self, body: dict) -> int:
        txn = body["transactionId"]
        km = self.keys[txn]
        peer = body["keyMaterial"]["dhPublicKey"]["keyValue"]
        nonce = body["keyMaterial"]["nonce"]
        self.hip_keys.setdefault(txn, set()).add((peer, nonce))
        self.pages.setdefault(txn, []).append((body["pageNumber"], body["pageCount"]))
        for entry in body["entries"]:
            self.ciphertexts.setdefault(txn, []).append((entry["content"], peer, nonce))
            plain = fidelius.decrypt(entry["content"], ours=km, peer_public_key_b64=peer, peer_nonce_b64=nonce)
            if fidelius.checksum(plain) != entry["checksum"]:
                self.checksum_failures += 1
            self.bundles.setdefault(txn, []).append((entry["careContextReference"], json.loads(plain), plain))
        return self.answer_status

    def summary(self) -> dict:
        """For the live check: counts and bundle SHAPES only (version, resource types, statuses) — never a value."""
        shapes = {t: [{"care_context": ref, "version": b.get("meta", {}).get("versionId"),
                       "types": sorted({e["resource"]["resourceType"] for e in b.get("entry", [])}),
                       "statuses": sorted({str(e["resource"].get("status")) for e in b.get("entry", [])
                                           if e["resource"]["resourceType"] in ("Composition", "DiagnosticReport")})}
                      for ref, b, _plain in entries] for t, entries in self.bundles.items()}
        return {"transactions": len(self.keys), "pages": {t: len(p) for t, p in self.pages.items()},
                "entries": {t: len(b) for t, b in self.bundles.items()}, "bundles": shapes,
                "checksum_failures": self.checksum_failures}
