"""Application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

import app.models_registry  # noqa: F401 — every model mapped before use
from app.billing.router_admin import router as billing_admin_router
from app.billing.router_lab import router as billing_lab_router
from app.catalogue.router import router as catalogue_router
from app.catalogue.router_admin import router as catalogue_admin_router
from app.catalogue.router_public import router as catalogue_public_router
from app.config import get_settings
from app.errors import install_error_handlers, note_nul_bytes
from app.joining.router import router as joining_router
from app.logging_setup import configure_logging
from app.members.authorisations import router as authorisations_router
from app.members.router import router as members_router
from app.members.router_self import router as members_self_router
from app.orders.router import router as orders_router
from app.orders.router_admin import router as orders_admin_router
from app.orders.router_lab import router as lab_orders_router
from app.orders.router_patient import router as patient_router
from app.people.router import router as auth_router
from app.results.router import router as results_router
from app.results.router_files import router as files_router
from app.results.router_lab import router as lab_results_router
from app.results.router_patient import router as patient_results_router
from app.webhooks.router import router as webhooks_router


@asynccontextmanager
async def _lifespan(app: FastAPI):
    from app import db

    # Refuse to start as the owner/superuser/schema-writer role (verified against the database,
    # not by variable names).
    await db.verify_database_role(db.get_engine())
    yield
    await db.dispose_engines()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging()
    interactive_docs = settings.ENVIRONMENT in ("local", "test")
    from fastapi import Depends

    from app.auth.deps import global_write_guard

    app = FastAPI(
        # Review round 1: deny-by-default for dashboard writes, app-wide (app/auth/deps.py).
        # Plan 03 reviews 2–3: a NUL character is noted here and refused right after authentication (422, not 500).
        dependencies=[Depends(note_nul_bytes), Depends(global_write_guard)],
        title="Neutral Health Order Network", version="0.1.0",
        # The public API schema is published everywhere (spec §10: integrators need it);
        # operator routes are excluded from it. The interactive docs pages only run locally.
        openapi_url="/api/v1/openapi.json",
        # Refuse oversized bodies before reading them (one 300 MB request grew the process to
        # 1.2 GB, unauthenticated). Upload routes (plan 04) raise their own limit explicitly.
        max_body_size=1_048_576,
        lifespan=_lifespan,
        docs_url="/docs" if interactive_docs else None,
        redoc_url="/redoc" if interactive_docs else None,
    )
    install_error_handlers(app)
    # Plan WEB B8 (W-5): no cache may keep an API answer — the outermost layer, so errors and 401s carry it too.
    from app.no_store import NoStoreMiddleware
    app.add_middleware(NoStoreMiddleware)
    app.include_router(members_router)
    app.include_router(members_self_router)
    app.include_router(auth_router)
    app.include_router(joining_router)
    app.include_router(authorisations_router)
    app.include_router(catalogue_router)
    app.include_router(catalogue_admin_router)
    app.include_router(catalogue_public_router)
    app.include_router(orders_router)
    app.include_router(orders_admin_router)
    app.include_router(patient_router)
    app.include_router(lab_orders_router)
    app.include_router(webhooks_router)
    app.include_router(results_router)
    app.include_router(lab_results_router)
    app.include_router(patient_results_router)
    app.include_router(files_router)
    app.include_router(billing_admin_router)
    app.include_router(billing_lab_router)
    # Plan 06: ABDM's callbacks, at fixed paths under ABDM_CALLBACK_MOUNT (outside /api/v1, not in the public schema).
    # Every route answers 404 ABDM_OFF while ABDM_ENABLED is false.
    from app.abdm.callbacks import make_router as abdm_callback_router
    from app.abdm.router_admin import router as abdm_admin_router
    from app.abdm.router_lab import router as abdm_lab_router
    from app.abdm.router_verify import router as abha_verify_router
    app.include_router(abdm_callback_router())
    app.include_router(abha_verify_router)
    app.include_router(abdm_admin_router)
    app.include_router(abdm_lab_router)        # review round 1 (spec M-9): the lab's own readiness view

    @app.get("/health", include_in_schema=False)
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready", include_in_schema=False)
    async def ready() -> JSONResponse:
        from app import db

        try:
            await db.verify_database_role(db.get_readiness_engine())
        except db.DatabaseRoleError:
            from app.errors import logger
            logger.error("readiness: connected with a database role the service must not use")
            return JSONResponse(status_code=503, content={"status": "not_ready", "reason": "database_role"})
        except Exception as exc:  # any failure means not ready
            from app.errors import describe_exception, logger
            logger.warning("readiness check failed: %s", describe_exception(exc))
            return JSONResponse(status_code=503, content={"status": "not_ready", "reason": "database"})
        return JSONResponse(status_code=200, content={"status": "ready"})

    app.state.settings = settings
    return app
