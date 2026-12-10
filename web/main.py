from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .api import router as api_router

app = FastAPI(title="Clendarbot Web")
app.include_router(api_router)

_dir = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(_dir / "templates"))


@app.get("/", response_class=HTMLResponse)
async def page_main(request: Request):
    return templates.TemplateResponse(request, "main.html")


@app.get("/users", response_class=HTMLResponse)
async def page_users(request: Request):
    return templates.TemplateResponse(request, "users.html")


@app.get("/jobs", response_class=HTMLResponse)
async def page_jobs(request: Request):
    return templates.TemplateResponse(request, "jobs.html")


@app.get("/calendar", response_class=HTMLResponse)
async def page_calendar(request: Request):
    return templates.TemplateResponse(request, "calendar.html")
