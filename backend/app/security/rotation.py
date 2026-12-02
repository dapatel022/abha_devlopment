"""Rotate PII_HMAC_KEY and/or PII_ENCRYPTION_KEY without an outage.

Copied from online-clinic/abha-identity-service/scripts/rotate_keys.py (2026-11-24) and made
generic over every table that stores protected values. Run as:

    python -m app.cli rotate-pii-keys [--dry-run] [--verify] [--batch-size N]

★★ WHY IT MUST EXIST. Changing the HMAC key makes every stored digest a lookup MISS — silently:
   a person who signed in yesterday looks like a stranger. Changing the encryption key makes every
   stored value unreadable. The dual-key window (``*_PREVIOUS``) keeps reads working; this converts
   the rows so the old key can then be retired.

★★ THE PROCEDURE — all four steps matter:
   1. Put the outgoing keys in PII_*_PREVIOUS and the new ones in PII_*; restart API and worker.
   2. ``rotate-pii-keys`` (batched, resumable, safe against a live service).
   3. ``rotate-pii-keys --verify`` until it exits 0.
   4. Remove PII_*_PREVIOUS; restart. (Skipping 4 leaves the old key able to read everything;
      skipping 3 and doing 4 makes unconverted rows unreadable forever.)

★ WHICH ROWS: those whose ``hmac_key_fp`` / ``enc_key_fp`` differ from the CURRENT keys' fingerprints
  (never a version number: the source service's version-number design matched nothing on the
  second rotation and its "verify" then reported success).
★ NEVER PRINTS VALUES: counts, table names, row ids and key fingerprints only.
★ THE CURRENT KEY ONLY (review round 2, security M-1 / S-2): the database lets a held-text row or a sent text change
  its key fingerprint only TO the fingerprint the OWNER registered as current (``register-key-fingerprints``, owner
  credentials) and only FROM one that is not current. ``rotate`` refuses to start until both target fingerprints are
  registered as current, so it never fails half-way on that rule.
★ UNREADABLE HELD TEXTS (review round 2, data M-2): ``phone_text_holds`` rows the summary sweep stamped ``unreadable_at``
  are skipped and reported (they are dead: never summed up, never sent), never a reason to stop the tables after them;
  ``--verify`` counts them apart. A value that cannot be decrypted elsewhere stops the run naming the table and row.
★ OTP codes in flight (5 minutes) are HMACs under the old key and stop verifying when PII_HMAC_KEY changes;
  people simply ask for a new code. Rotate outside busy hours.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import get_settings
from app.security import crypto


@dataclass(frozen=True)
class ProtectedValue:
    prefix: str        # <prefix>_digest and <prefix>_encrypted
    purpose: str       # "phone", "email", or "channel" (decided per row from its `channel` column)


@dataclass(frozen=True)
class ProtectedTable:
    table: str
    values: tuple[ProtectedValue, ...]
    #: Encrypted columns with no digest (e.g. a message body).
    encrypted_only: tuple[str, ...] = field(default=())
    #: Rows never converted (review round 2, data M-2): a SQL condition, reported apart.
    skip_when: str | None = None

    @property
    def needs_channel(self) -> bool:
        return any(v.purpose == "channel" for v in self.values)


#: EVERY table holding a protected value. tests/test_rotation.py fails if a model gains an
#: ``*_encrypted`` column that is not listed here.
PROTECTED_TABLES: tuple[ProtectedTable, ...] = (
    ProtectedTable("users", (ProtectedValue("phone", "phone"), ProtectedValue("email", "email"))),
    ProtectedTable("members", (ProtectedValue("contact_phone", "phone"), ProtectedValue("contact_email", "email"))),
    ProtectedTable("member_invites", (ProtectedValue("destination", "channel"),)),
    ProtectedTable("outgoing_messages", (ProtectedValue("destination", "channel"),),
                   encrypted_only=("body_encrypted",)),
    ProtectedTable("otp_challenges", (ProtectedValue("destination", "channel"),)),
    # Plan 04A: the order's phone (links and OTPs go there) and the patient's ABHA number.
    ProtectedTable("orders", (ProtectedValue("phone", "phone"), ProtectedValue("abha", "abha"),
                              ProtectedValue("abha_address", "abha_address"))),
    ProtectedTable("patients", (ProtectedValue("abha", "abha"), ProtectedValue("abha_address", "abha_address"))),
    # Plan 05 (P5-19): the phone a held routine text was for (its morning summary goes there).
    ProtectedTable("phone_text_holds", (ProtectedValue("phone", "phone"),), skip_when="unreadable_at IS NOT NULL"),
    # Plan 04A: webhook signing secrets (encrypted only: we sign with them).
    ProtectedTable("member_webhook_secrets", (), encrypted_only=("secret_encrypted",)),
    # Plan 04B: each report file's data key (wrapped with the PII encryption key; re-wrapping never touches the object).
    ProtectedTable("report_files", (), encrypted_only=("data_key_encrypted",)),
    # Plan 06 (P6-34): every ABDM protected value — bodies, tokens, push URLs, HIU keys, artefacts, ABHA addresses.
    ProtectedTable("abdm_requests", (), encrypted_only=("body_encrypted",)),
    ProtectedTable("abdm_callbacks", (), encrypted_only=("body_encrypted",)),
    ProtectedTable("abdm_link_tokens", (ProtectedValue("abha_address", "abha_address"),),
                   encrypted_only=("token_encrypted",)),
    ProtectedTable("abdm_patient_refs", (ProtectedValue("abha_address", "abha_address"),)),
    ProtectedTable("abdm_care_contexts", (ProtectedValue("abha_address", "abha_address"),)),
    ProtectedTable("abdm_consent_artefacts", (ProtectedValue("patient_abha_address", "abha_address"),),
                   encrypted_only=("raw_encrypted",)),
    ProtectedTable("abdm_hi_transfers", (), encrypted_only=("push_url_encrypted", "hiu_key_encrypted")),
    ProtectedTable("abha_verifications", (ProtectedValue("abha", "abha"), ProtectedValue("abha_address", "abha_address"))),
    # Plan 06 review round 3 (data M-2): the patient-named ABHA number's digest is re-keyed from its ciphertext (0075).
    # An OLDER attempt holds only the digest: it is skipped and reported (it keeps its own, truthful fingerprint) — it
    # is closed and its txn gone, so nothing in it needs to be read again.
    ProtectedTable("abha_verification_attempts", (ProtectedValue("abha_address", "abha_address"),
                                                  ProtectedValue("abha", "abha")),
                   encrypted_only=("txn_encrypted",),
                   skip_when="abha_digest IS NOT NULL AND abha_encrypted IS NULL"),
)

#: Plan 06 review round 3 (data M-2): KEYED digest columns the rotation cannot re-key (no ciphertext beside them), each
#: with the reason — tests/test_rotation.py fails if a new keyed digest is neither rotated nor listed here.
DIGESTS_NOT_ROTATED: dict[tuple[str, str], str] = {
    ("orders", "code_digest"): "a 'decide later' code lives only while the patient decides; look-ups try every "
                               "configured key (patients.code_digests), so it works until the previous key is retired "
                               "— a code issued before the rotation then stops matching (KNOWN-BUGS NB-033)",
    ("order_code_attempts", "code_digest"): "a lab's code look-up record, counted for an hour (rate limits); never "
                                            "looked up after that",
}


def covered_columns() -> set[tuple[str, str]]:
    cols = set()
    for t in PROTECTED_TABLES:
        cols |= {(t.table, f"{v.prefix}_encrypted") for v in t.values}
        cols |= {(t.table, c) for c in t.encrypted_only}
    return cols


def _digest_purpose(value: ProtectedValue, channel: str | None) -> str:
    if value.purpose != "channel":
        return value.purpose
    return "email" if channel == "EMAIL" else "phone"


class RotationError(SystemExit):
    pass


def target_fingerprints() -> tuple[str, str]:
    s = get_settings()
    return crypto.key_fingerprint(s.PII_HMAC_KEY), crypto.key_fingerprint(s.PII_ENCRYPTION_KEY)


def _old_key(t: ProtectedTable) -> str:
    # Rows written with no digest at all (e.g. a member with no contact) have NULL fingerprints only
    # when they hold nothing protected; those are never stale.
    return "(hmac_key_fp IS NOT NULL AND (hmac_key_fp <> :hf OR enc_key_fp <> :ef))"


def _stale(t: ProtectedTable) -> str:
    return _old_key(t) + (f" AND NOT ({t.skip_when})" if t.skip_when else "")


def _decrypt(t: ProtectedTable, row_id, ciphertext: str) -> str:
    """Review round 2 (data M-2): a value that cannot be read stops the run naming the table and the row (never the
    value) — before, the error named neither."""
    try:
        return crypto.decrypt(ciphertext)  # current, then previous key
    except Exception as exc:
        raise RotationError(f"Cannot decrypt {t.table} row {row_id} ({type(exc).__name__}). Do NOT retire the previous "
                            "key; investigate this row first.") from None


async def unregistered_targets() -> list[str]:
    """Review round 2 (security M-1, S-2): which of the target keys' fingerprints the owner has not registered as the
    CURRENT one of its kind yet."""
    from app.db import get_engine
    hf, ef = target_fingerprints()
    async with get_engine().connect() as conn:
        known = set((await conn.execute(sa.text("SELECT fingerprint || ':' || key_kind FROM key_fingerprints "
                                                "WHERE is_current"))).scalars())
    return [name for name, fp, kind in (("PII_HMAC_KEY", hf, "HMAC"), ("PII_ENCRYPTION_KEY", ef, "ENCRYPTION"))
            if f"{fp}:{kind}" not in known]


async def skipped() -> dict[str, int]:
    """Rows on an older key that rotation skips on purpose (data M-2: unreadable held texts), per table."""
    from app.db import get_engine
    hf, ef = target_fingerprints()
    counts = {}
    async with get_engine().connect() as conn:
        for t in PROTECTED_TABLES:
            if t.skip_when:
                counts[t.table] = (await conn.execute(sa.text(
                    f"SELECT count(*) FROM {t.table} WHERE {_old_key(t)} AND ({t.skip_when})"),
                    {"hf": hf, "ef": ef})).scalar_one()
    return counts


async def _convert_table(engine: AsyncEngine, t: ProtectedTable, batch_size: int, dry_run: bool) -> int:
    hf, ef = target_fingerprints()
    columns = ["id"] + (["channel::text AS channel"] if t.needs_channel else [])
    columns += [f"{v.prefix}_encrypted" for v in t.values] + list(t.encrypted_only)
    converted, seen = 0, set()
    while True:
        async with engine.begin() as conn:
            rows = (await conn.execute(sa.text(
                f"SELECT {', '.join(columns)} FROM {t.table} WHERE {_stale(t)} "
                "ORDER BY id LIMIT :n FOR UPDATE SKIP LOCKED"), {"hf": hf, "ef": ef, "n": batch_size})).mappings().all()
            if not rows:
                return converted
            for row in rows:
                if row["id"] in seen:
                    # ★ A loop that cannot make progress must stop, not spin (lesson from the source script).
                    raise RotationError(f"Rotation stalled on {t.table}: a converted row still matches. "
                                        "Do NOT retire the previous key; investigate first.")
                seen.add(row["id"])
                values: dict = {"id": row["id"], "hf": hf, "ef": ef}
                sets = ["hmac_key_fp = :hf", "enc_key_fp = :ef"]
                for v in t.values:
                    ciphertext = row[f"{v.prefix}_encrypted"]
                    if ciphertext is None:
                        continue
                    plaintext = _decrypt(t, row["id"], ciphertext)
                    purpose = _digest_purpose(v, row.get("channel"))
                    values[f"{v.prefix}_d"] = crypto.lookup_digest(plaintext, purpose=purpose)
                    values[f"{v.prefix}_e"] = crypto.encrypt(plaintext)
                    sets += [f"{v.prefix}_digest = :{v.prefix}_d", f"{v.prefix}_encrypted = :{v.prefix}_e"]
                for column in t.encrypted_only:
                    if row[column] is not None:
                        values[f"{column}_e"] = crypto.encrypt(_decrypt(t, row["id"], row[column]))
                        sets.append(f"{column} = :{column}_e")
                if not dry_run:
                    await conn.execute(sa.text(f"UPDATE {t.table} SET {', '.join(sets)} WHERE id = :id"), values)
            converted += len(rows)
            if dry_run:
                return converted  # one batch read and decrypted: proves the previous key reads the data


async def rotate(batch_size: int = 500, dry_run: bool = False) -> dict[str, int]:
    from app.db import get_engine

    s = get_settings()
    if not s.PII_HMAC_KEY_PREVIOUS and not s.PII_ENCRYPTION_KEY_PREVIOUS:
        raise RotationError("Refusing to run: neither PII_HMAC_KEY_PREVIOUS nor PII_ENCRYPTION_KEY_PREVIOUS is set. "
                            "Without the outgoing key nothing can be read, and every row would look converted.")
    if not dry_run and (missing := await unregistered_targets()):
        raise RotationError(f"Refusing to run: the fingerprints of {', '.join(missing)} are not registered as current. Run "
                            "'python -m app.cli register-key-fingerprints' with the OWNER credentials first; nothing "
                            "was converted.")
    engine = get_engine()
    return {t.table: await _convert_table(engine, t, batch_size, dry_run) for t in PROTECTED_TABLES}


async def remaining() -> dict[str, int]:
    from app.db import get_engine

    hf, ef = target_fingerprints()
    counts = {}
    async with get_engine().connect() as conn:
        for t in PROTECTED_TABLES:
            counts[t.table] = (await conn.execute(sa.text(
                f"SELECT count(*) FROM {t.table} WHERE {_stale(t)}"), {"hf": hf, "ef": ef})).scalar_one()
    return counts
