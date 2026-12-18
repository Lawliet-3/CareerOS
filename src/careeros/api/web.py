from functools import lru_cache
from importlib.resources import files

from fastapi import APIRouter, Response
from fastapi.responses import HTMLResponse

web_router = APIRouter(include_in_schema=False)


@lru_cache
def _read_web_asset(filename: str) -> str:
    return files("careeros.web").joinpath(filename).read_text(encoding="utf-8")


@web_router.get("/")
def dashboard_index() -> HTMLResponse:
    return HTMLResponse(_read_web_asset("index.html"))


@web_router.get("/assets/styles.css")
def dashboard_styles() -> Response:
    return Response(content=_read_web_asset("styles.css"), media_type="text/css; charset=utf-8")


@web_router.get("/assets/app.js")
def dashboard_script() -> Response:
    return Response(
        content=_read_web_asset("app.js"),
        media_type="application/javascript; charset=utf-8",
    )
