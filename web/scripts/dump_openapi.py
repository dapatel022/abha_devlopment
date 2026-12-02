"""Dump the API's OpenAPI schema WITHOUT a database, a running API or any secret (plan WEB task A2).

Usage: python dump_openapi.py <backend folder> <out.json> public|operator   (ONE schema per process: the operator
dump patches FastAPI before the app is first built, which a process that already built the app cannot undo.)

* public   — exactly what the API publishes at /api/v1/openapi.json.
* operator — the operator routes (/api/v1/admin/...) the API keeps out of its published schema, with every
                  component; built by forcing ``include_in_schema`` on while the app object is created. The web app
                  only reads TYPES from it; nothing here changes what the API publishes.

Settings: no env file is read (ORDER_NETWORK_NO_ENV_FILE); throwaway keys are generated for this process only; the
database URL points nowhere (creating the app object opens no connection — engines are made lazily).
"""
import json
import os
import secrets
import sys


def _settings_env() -> None:
    from cryptography.fernet import Fernet

    os.environ.update({
        "ORDER_NETWORK_NO_ENV_FILE": "1",
        "ENVIRONMENT": "test",
        "DATABASE_URL": "postgresql+asyncpg://schema_dump:unused@127.0.0.1:9/unused",
        "PII_HMAC_KEY": secrets.token_hex(32),
        "AUDIT_REF_KEY": secrets.token_hex(32),
        "PII_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "ABDM_ENABLED": "false",
    })


def _public() -> dict:
    from app.main import create_app

    return create_app().openapi()


def _operator() -> dict:
    import fastapi.routing as routing

    def forced(init):
        def wrapper(self, *args, **kwargs):
            if "include_in_schema" in kwargs:
                kwargs["include_in_schema"] = True
            init(self, *args, **kwargs)
            if hasattr(self, "include_in_schema"):
                self.include_in_schema = True
        return wrapper

    routing.APIRoute.__init__ = forced(routing.APIRoute.__init__)
    routing.APIRouter.__init__ = forced(routing.APIRouter.__init__)
    from app.main import create_app

    schema = create_app().openapi()
    schema["paths"] = {p: ops for p, ops in schema["paths"].items() if p.startswith("/api/v1/admin/")}
    return schema


def main() -> None:
    backend, out, which = sys.argv[1:4]
    if which not in ("public", "operator"):
        raise SystemExit("usage: dump_openapi.py <backend folder> <out.json> public|operator")
    sys.path.insert(0, backend)
    _settings_env()
    schema = _public() if which == "public" else _operator()
    with open(out, "w", encoding="utf-8") as f:
        json.dump(schema, f, indent=2, sort_keys=True, ensure_ascii=False)
        f.write("\n")


if __name__ == "__main__":
    main()
