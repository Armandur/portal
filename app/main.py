"""Portal: tjänsteportal för delad dev-VM (ubuntu-ai).

App-instans, lifespan och router-registrering.
"""

import asyncio
import os
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import BASE_DIR, PORTAL_PORT
from app.database import init_db, upsert_service
from app.delningar import clean_expired_shares
from app.ledger import import_ledger, write_ledger
from app.ports import clean_dead_ephemeral_services
from app import stadning
from app.routes import api, pages
from app.routes import beslut as beslut_routes
from app.routes import delningar as delningar_routes
from app.routes import stadning as stadning_routes
from app.routes import fjarrjobb as fjarrjobb_routes
from app.routes import modelljobb as modelljobb_routes
from app.routes import ollama as ollama_routes
from app import beslut, modelljobb, modelljobb_notis, ollama, testruns
from app import anropsraknare
from app.routes import datorkraft as datorkraft_routes, datorkraft_sidor


def _register_self() -> None:
    """Registrerar/uppdaterar portalen själv i registret vid start.

    kind/unit sätts så portalens eget kort får en loggknapp (journalen för
    uniten). Det ger inte en stoppknapp: `controllable` kräver att unitfilen
    är märkt X-Portal-Managed=true, vilket portal.service inte är.
    """
    upsert_service({
        "name": "portal",
        "project": "portal",
        "port": PORTAL_PORT,
        "pid": os.getpid(),
        "description": "Tjänsteportal: register, portverktyg och dokumentation",
        "url_path": "/",
        "docs_path": str(BASE_DIR / "README.md"),
        "started_by": "portal (självregistrering)",
        "kind": "systemd",
        "unit": "portal.service",
    })


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    testruns.init_schema()
    beslut.init_schema()
    modelljobb.init_schema()
    ollama.ensure_seed()
    import_ledger()
    clean_dead_ephemeral_services()
    _register_self()
    write_ledger()
    clean_expired_shares()
    modelljobb.stada()
    modelljobb_notis.starta_vakt()
    anropsraknare.starta()
    stadvakt = asyncio.create_task(stadning.folj_driftlaget())
    try:
        yield
    finally:
        stadvakt.cancel()
        with suppress(asyncio.CancelledError):
            await stadvakt
        anropsraknare.stoppa()


app = FastAPI(
    title="Portal",
    description="Tjänsteportal för delad dev-VM",
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url=None,
)


@app.exception_handler(RequestValidationError)
async def ogiltig_indata(request: Request, exc: RequestValidationError):
    """FastAPI:s vanliga 422, även när det avvisade värdet är NaN eller oändligt.

    Standardsvaret upprepar värdet, och JSON kan inte bära det. Då blev
    svaret 500 i stället för 422.
    """
    try:
        return await request_validation_exception_handler(request, exc)
    except ValueError:
        fel = [{k: v for k, v in f.items() if k != "input"} for f in exc.errors()]
        return JSONResponse({"detail": jsonable_encoder(fel)}, status_code=422)


app.add_middleware(anropsraknare.Raknare)
app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")
app.include_router(api.router)
app.include_router(delningar_routes.router)
app.include_router(stadning_routes.router)
app.include_router(ollama_routes.router)
app.include_router(modelljobb_routes.router)
app.include_router(fjarrjobb_routes.router)
app.include_router(datorkraft_routes.router)
app.include_router(beslut_routes.router)
app.include_router(datorkraft_sidor.router)
app.include_router(pages.router)
