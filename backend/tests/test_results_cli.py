"""Plan 04B: operator checks for report storage (used by the live check) — through the REAL command line."""

from __future__ import annotations

from tests.results_helpers import H, add_report, at_sample
from tests.test_rotation import _cli


def test_storage_check_proves_the_bucket_is_private_and_reachable():
    result = _cli("storage-check")
    assert result.returncode == 0, result.stderr
    lines = dict(line.split("\t") for line in result.stdout.strip().splitlines())
    assert lines == {"round_trip": "ok", "stored_bytes_are_ciphertext": "yes", "anonymous_read": "refused",
                     "bucket_listing": "refused"}


async def test_report_object_check_shows_the_object_is_not_the_pdf(client, make_member_key, owner_conn):
    w, order_id = await at_sample(client, make_member_key, owner_conn)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    result = _cli("report-object-check", rep["file_id"])
    assert result.returncode == 0, result.stderr
    lines = dict(line.split("\t") for line in result.stdout.strip().splitlines())
    assert lines == {"object_starts_with_pdf": "no", "object_contains_pdf_text": "no",
                     "decrypts_to_the_uploaded_file": "yes"}
    assert "report-files" not in result.stdout and "127.0.0.1" not in result.stdout
    assert _cli("report-object-check", "00000000-0000-0000-0000-000000000000").returncode == 1
