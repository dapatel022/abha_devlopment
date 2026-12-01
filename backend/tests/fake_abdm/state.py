"""What the fake gateway remembers: every request it received, its controls, and its test keys."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@dataclass
class FakeRequest:
    op: str
    method: str
    path: str
    headers: dict[str, str]
    body: Any
    #: Values the fake decrypted (RSA-OAEP-SHA1) from the body — what ABDM would read.
    decrypted: dict[str, str] = field(default_factory=dict)


def _rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class FakeState:
    requests: list[FakeRequest] = field(default_factory=list)
    session_calls: int = 0
    tokens_issued: list[str] = field(default_factory=list)
    expires_in: int = 1200
    #: op -> list of (http_status, code) answered next, in order.
    error_next: dict[str, list[tuple[int, str | None]]] = field(default_factory=dict)
    #: Chaos for callbacks the fake posts.
    duplicate: int = 0
    reorder: bool = False
    foreign_hip: str | None = None
    drop_bearer: bool = False
    hold: bool = False
    held: list[tuple[str, dict, dict]] = field(default_factory=list)
    #: Callback answers: op -> "SUCCESS" / an error code, for the next answers of that op.
    answer_next: dict[str, list[str]] = field(default_factory=dict)
    #: Callbacks posted to us: (path, headers, body, our HTTP status).
    callbacks_sent: list[tuple[str, dict, dict, int]] = field(default_factory=list)
    bridge_services: list[dict] = field(default_factory=list)
    #: M1 (ABHA) — the test keys and the person the fake knows.
    abha_key: rsa.RSAPrivateKey = field(default_factory=_rsa_key)
    phr_key: rsa.RSAPrivateKey = field(default_factory=_rsa_key)
    otp: str = "123456"
    profile: dict = field(default_factory=lambda: {
        "ABHANumber": "91-2345-6789-0123", "preferredAbhaAddress": "meena.test@sbx", "firstName": "Meena",
        "lastName": "Test", "gender": "F", "yearOfBirth": "1984", "mobile": "9812300401", "kycVerified": True,
        "status": "ACTIVE"})
    #: C-7: the ABHAs this fake ABDM knows (None = every one); others are "not found" on search / OTP request.
    known_addresses: set[str] | None = None
    known_numbers: set[str] | None = None
    #: The accounts LOGIN_VERIFY returns (default: the profile's own number).
    accounts: list[dict] | None = None
    counter: int = 0
    #: Review C-1: the fake signs every callback's bearer token (RS256) with this TEST key; our receiver verifies it.
    callback_key: rsa.RSAPrivateKey = field(default_factory=_rsa_key)
    #: Review round 2 (Q-14): the fake signs each consent artefact (RS256 over the canonical consent detail) with this
    #: TEST key; a test may replace the signature to prove an unverified artefact serves nothing.
    consent_key: rsa.RSAPrivateKey = field(default_factory=_rsa_key)
    consent_signature_override: str | None = None
    token_issuer: str = "https://fake-abdm.test/gateway"
    token_audience: str = "rhx-bridge-test"
    jwks_fetches: int = 0
    jwks_down: bool = False
    #: The fake HIU (tests/fake_abdm/hiu.py) — what it received and decrypted.
    hiu: Any = None
    #: Review round 1 (P-8): the fake HIU's dataPushUrl follows the fake's own port (server.py --port).
    hiu_push_url: str = "http://127.0.0.1:8350/_hiu/push"

    def public_key_b64(self, kind: str = "abha") -> str:
        key = self.abha_key if kind == "abha" else self.phr_key
        der = key.public_key().public_bytes(serialization.Encoding.DER,
                                            serialization.PublicFormat.SubjectPublicKeyInfo)
        return base64.b64encode(der).decode()

    def callback_public_key_b64(self) -> str:
        der = self.callback_key.public_key().public_bytes(serialization.Encoding.DER,
                                                          serialization.PublicFormat.SubjectPublicKeyInfo)
        return base64.b64encode(der).decode()

    def consent_public_key_b64(self) -> str:
        der = self.consent_key.public_key().public_bytes(serialization.Encoding.DER,
                                                         serialization.PublicFormat.SubjectPublicKeyInfo)
        return base64.b64encode(der).decode()

    def sign_consent(self, detail: dict) -> str:
        import json

        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        if self.consent_signature_override is not None:
            return self.consent_signature_override
        signed = json.dumps(detail, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        return base64.b64encode(self.consent_key.sign(signed, padding.PKCS1v15(), hashes.SHA256())).decode()

    def callback_token(self) -> str:
        import json
        import time

        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        def b64(data: bytes) -> str:
            return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
        now = int(time.time())
        head = b64(json.dumps({"alg": "RS256", "typ": "JWT", "kid": "fake-1"}).encode())
        import uuid
        # Review round 2 (Q-14): one token per callback (a ``jti``) — the replay store refuses a token re-used with
        # another body.
        body = b64(json.dumps({"iss": self.token_issuer, "aud": self.token_audience, "iat": now,
                               "exp": now + 300, "jti": str(uuid.uuid4())}).encode())
        sig = self.callback_key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{head}.{body}.{b64(sig)}"

    def jwks(self) -> dict:
        numbers = self.callback_key.public_key().public_numbers()

        def b64(n: int) -> str:
            return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()
        return {"keys": [{"kty": "RSA", "kid": "fake-1", "use": "sig", "alg": "RS256", "n": b64(numbers.n),
                          "e": b64(numbers.e)}]}

    def next_id(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter}"
