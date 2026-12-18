from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from careeros.api.routes import router
from careeros.api.web import web_router
from careeros.config import get_settings
from careeros.db.session import dispose_engine


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Career intelligence grounded in auditable job-market data.",
        lifespan=lifespan,
    )
    application.include_router(router)
    application.include_router(web_router)
    return application


app = create_app()
