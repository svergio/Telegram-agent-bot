from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .api import router as api_router

app = FastAPI(title="Adamat Admin")
app.include_router(api_router)

_dir = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(_dir / "templates"))


@app.get("/", response_class=HTMLResponse)
async def page_main(request: Request):
    return templates.TemplateResponse(request, "main.html")


@app.get("/partners", response_class=HTMLResponse)
async def page_partners(request: Request):
    return templates.TemplateResponse(request, "partners.html")


@app.get("/usage", response_class=HTMLResponse)
async def page_usage(request: Request):
    return templates.TemplateResponse(request, "usage.html")


@app.get("/users", response_class=HTMLResponse)
async def page_users(request: Request):
    return templates.TemplateResponse(request, "users.html")


@app.get("/jobs", response_class=HTMLResponse)
async def page_jobs(request: Request):
    return templates.TemplateResponse(request, "jobs.html")
