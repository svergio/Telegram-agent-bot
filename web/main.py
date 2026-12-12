from pathlib import Path

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from config import product_short_name
from domain.access import get_access_policy

from .api import _admin_token_ok, _extract_admin_token, require_admin, router as api_router
from .config import WEB_ADMIN_TOKEN

_short = product_short_name()
app = FastAPI(title=f"{_short} Admin")
app.include_router(api_router)

_dir = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(_dir / "templates"))

_policy = get_access_policy()
for key, value in _policy.template_globals().items():
    templates.env.globals[key] = value
_policy.register_admin_routes(app, templates)


def _maybe_set_admin_cookie(request: Request, response: Response) -> None:
    if not WEB_ADMIN_TOKEN:
        return
    token = _extract_admin_token(request)
    if token and _admin_token_ok(token):
        response.set_cookie(
            key="admin_token",
            value=token,
            httponly=True,
            samesite="strict",
            max_age=60 * 60 * 12,
            path="/",
        )


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
async def page_main(request: Request):
    resp = templates.TemplateResponse(request, "main.html")
    _maybe_set_admin_cookie(request, resp)
    return resp


@app.get("/usage", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
async def page_usage(request: Request):
    resp = templates.TemplateResponse(request, "usage.html")
    _maybe_set_admin_cookie(request, resp)
    return resp


@app.get("/users", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
async def page_users(request: Request):
    resp = templates.TemplateResponse(request, "users.html")
    _maybe_set_admin_cookie(request, resp)
    return resp


@app.get("/jobs", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
async def page_jobs(request: Request):
    resp = templates.TemplateResponse(request, "jobs.html")
    _maybe_set_admin_cookie(request, resp)
    return resp


@app.get("/calendar", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
async def page_calendar(request: Request):
    resp = templates.TemplateResponse(request, "calendar.html")
    _maybe_set_admin_cookie(request, resp)
    return resp
