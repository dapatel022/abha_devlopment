"""A small S3 client: AWS Signature Version 4 over httpx (ruling R4B-1), path-style addressing (MinIO).

★ WHY NOT boto3: three calls are needed (PUT an object, GET one as a stream, a probe), the service is async end to end
  (a blocking SDK call would defeat request timeouts and the worker's SIGTERM handling), and every new dependency is
  code we must review. ``authorization_header`` is checked against AWS's published example
  (``tests/test_storage.py``) and every call against the real local MinIO.
★ NOTHING IDENTIFYING IN ERRORS OR LOGS: a ``StorageError`` carries the HTTP status and an S3 error CODE only — never the
  endpoint, the bucket, the key or a response body. httpx's own request logging is held at WARNING
  (``logging_setup.quiet_libraries``).
★ CREDENTIALS: a restricted MinIO user (GetObject/PutObject on one bucket), never the root user; the root credentials are
  refused in the service's env file (``config._FORBIDDEN_IN_SERVICE_ENV``).
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx

from app.config import get_settings

EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
_ERROR_CODE = re.compile(rb"<Code>([A-Za-z]{1,64})</Code>")


class StorageError(Exception):
    """The storage refused or failed a call. ``status`` (HTTP or 0 for a network failure) and ``code`` only."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"storage call failed: HTTP {status} {code}")
        self.status = status
        self.code = code


class StorageNotConfigured(StorageError):
    def __init__(self) -> None:
        super().__init__(0, "NOT_CONFIGURED")


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def authorization_header(*, method: str, host: str, path: str, query: str, headers: dict[str, str],
                         payload_hash: str, amz_date: str, access_key: str, secret_key: str, region: str,
                         service: str = "s3") -> str:
    """The SigV4 ``Authorization`` value. ``headers``: extra headers to sign (lowercase names); ``host``,
    ``x-amz-content-sha256`` and ``x-amz-date`` are always signed. ``path`` is already URI-encoded."""
    signed = {**{k.lower(): v.strip() for k, v in headers.items()}, "host": host,
              "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    names = sorted(signed)
    canonical = "\n".join([method, path, query, "".join(f"{n}:{signed[n]}\n" for n in names), ";".join(names),
                           payload_hash])
    day = amz_date[:8]
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(f"AWS4{secret_key}".encode(), day), region), service), "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={access_key}/{scope},SignedHeaders={';'.join(names)},Signature={signature}"


@dataclass(frozen=True)
class S3Client:
    endpoint: str
    region: str
    bucket: str
    access_key: str
    secret_key: str
    timeout: float

    def _signed(self, method: str, path: str, payload_hash: str, extra: dict[str, str] | None = None
                ) -> tuple[str, dict[str, str]]:
        parts = urlsplit(self.endpoint)
        host = parts.netloc
        amz_date = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        encoded = quote(path, safe="/-_.~")
        headers = {**(extra or {})}
        auth = authorization_header(method=method, host=host, path=encoded, query="", headers=headers,
                                    payload_hash=payload_hash, amz_date=amz_date, access_key=self.access_key,
                                    secret_key=self.secret_key, region=self.region)
        return f"{parts.scheme}://{host}{encoded}", {**headers, "Host": host, "x-amz-date": amz_date,
                                                     "x-amz-content-sha256": payload_hash, "Authorization": auth}

    def _object_path(self, key: str) -> str:
        return f"/{self.bucket}/{key}"

    @staticmethod
    async def _raise_for(response: httpx.Response) -> None:
        if response.status_code < 300:
            return
        body = await response.aread()
        match = _ERROR_CODE.search(body[:2048])
        raise StorageError(response.status_code, match.group(1).decode() if match else "HTTP_ERROR")

    async def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        """Create only: ``If-None-Match: *`` makes the storage refuse (412) a PUT onto an existing key, so a bug in this
        service never replaces a stored report (review round 1, M-3). This is OUR client's promise only — the same
        credential used elsewhere can PUT without the header (review round 2, security N-3). What protects the file then
        is the BUCKET: ``docker/minio/init.sh`` turns on versioning (an overwrite keeps the original version; the service
        user cannot read old versions, list or delete), and the envelope encryption is bound to the file's row, so a
        replaced object is refused at download — never served altered. Hosting must keep versioning (or object lock)
        on (KNOWN-BUGS NB-015)."""
        url, headers = self._signed("PUT", self._object_path(key), hashlib.sha256(data).hexdigest(),
                                    {"content-type": content_type, "if-none-match": "*"})
        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as http:
                response = await http.put(url, content=data, headers=headers)
                await self._raise_for(response)
        except httpx.HTTPError as exc:
            raise StorageError(0, type(exc).__name__) from None

    @asynccontextmanager
    async def stream(self, key: str, chunk_size: int = 65536) -> AsyncIterator[AsyncIterator[bytes]]:
        """``async with client.stream(key) as chunks: async for c in chunks: ...`` — raises ``StorageError`` on a
        missing object or a refusal BEFORE yielding (so a caller can still answer with an error)."""
        url, headers = self._signed("GET", self._object_path(key), EMPTY_SHA256)
        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as http, \
                    http.stream("GET", url, headers=headers) as response:
                await self._raise_for(response)
                yield response.aiter_bytes(chunk_size)
        except httpx.HTTPError as exc:
            raise StorageError(0, type(exc).__name__) from None

    async def head(self, key: str) -> None:
        """The object exists and this user may read it (HeadObject needs only s3:GetObject) — or ``StorageError``."""
        url, headers = self._signed("HEAD", self._object_path(key), EMPTY_SHA256)
        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as http:
                response = await http.head(url, headers=headers)
        except httpx.HTTPError as exc:
            raise StorageError(0, type(exc).__name__) from None
        if response.status_code >= 300:
            raise StorageError(response.status_code, "HEAD_FAILED")

    async def get(self, key: str) -> bytes:
        async with self.stream(key) as chunks:
            return b"".join([c async for c in chunks])

    async def probe(self, method: str, path: str) -> tuple[int, bytes]:
        """A signed call to any ``path`` with no body: ``(status, first 4 KiB of the answer)``. For checks only
        (``storage-check``, tests): this user must not list the bucket nor reach another bucket."""
        url, headers = self._signed(method, path, EMPTY_SHA256)
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as http:
            response = await http.request(method, url, headers=headers)
            return response.status_code, response.content[:4096]


def client() -> S3Client:
    s = get_settings()
    if not (s.STORAGE_ENDPOINT_URL and s.STORAGE_BUCKET and s.STORAGE_ACCESS_KEY and s.STORAGE_SECRET_KEY):
        raise StorageNotConfigured()
    return S3Client(endpoint=s.STORAGE_ENDPOINT_URL.rstrip("/"), region=s.STORAGE_REGION, bucket=s.STORAGE_BUCKET,
                    access_key=s.STORAGE_ACCESS_KEY, secret_key=s.STORAGE_SECRET_KEY,
                    timeout=s.STORAGE_TIMEOUT_SECONDS)
